import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  MAX_MANUAL_CHECK_RUNS_PER_HOUR,
  MAX_MANUAL_SCENARIO_RUNS_PER_HOUR,
  MAX_PROJECTS_PER_ACCOUNT,
  MAX_SCAN_INTERVAL_MINUTES,
  MAX_SCENARIOS_PER_PROJECT,
  MIN_SCAN_INTERVAL_MINUTES,
  parseScanIntervalMinutes
} from "./limits";

function readRepositoryFile(pathFromRepositoryRoot: string): string {
  return readFileSync(
    fileURLToPath(new URL(`../../../${pathFromRepositoryRoot}`, import.meta.url)),
    "utf-8"
  );
}

/** 서버의 한도 파일에서 `NAME = 숫자` 한 줄을 읽는다. 없으면 조용히 넘어가지 않고 실패한다. */
function readApiLimit(name: string): number {
  const source = readRepositoryFile("apps/api/src/aim_api/limits.py");
  const match = new RegExp(`^${name}\\s*=\\s*([0-9_]+)\\s*$`, "m").exec(source);

  if (match === null) {
    throw new Error(`${name} was not found in apps/api/src/aim_api/limits.py`);
  }

  return Number(match[1].replace(/_/g, ""));
}

type IntegerBounds = { minimum?: number; maximum?: number; type?: string };

type OpenApiSnapshot = {
  components: {
    schemas: Record<
      string,
      { properties: Record<string, IntegerBounds & { anyOf?: IntegerBounds[] }> }
    >;
  };
};

function readPublishedScanIntervalBounds(schemaName: string): IntegerBounds {
  const snapshot = JSON.parse(readRepositoryFile("docs/api/openapi.json")) as OpenApiSnapshot;
  const property = snapshot.components.schemas[schemaName].properties.scan_interval_minutes;
  const bounds = property.anyOf?.find((candidate) => candidate.type === "integer") ?? property;

  return { minimum: bounds.minimum, maximum: bounds.maximum };
}

describe("scan interval bounds", () => {
  // 화면이 미리 거르는 범위가 서버가 받는 범위와 다르면, 서버가 받을 값을 화면이
  // 막거나 서버가 거절할 값을 화면이 통과시킨다.
  it.each(["ProjectCreate", "ProjectUpdate"])(
    "match the bounds the API publishes for %s",
    (schemaName) => {
      expect(readPublishedScanIntervalBounds(schemaName)).toEqual({
        minimum: MIN_SCAN_INTERVAL_MINUTES,
        maximum: MAX_SCAN_INTERVAL_MINUTES
      });
    }
  );
});

describe("account limits shown in messages", () => {
  // 이 숫자들은 안내 문구에 그대로 들어간다. 서버 값과 어긋나면 문구가 거짓이 된다.
  it("match the limits the API enforces", () => {
    expect({
      minScanIntervalMinutes: MIN_SCAN_INTERVAL_MINUTES,
      maxProjectsPerAccount: MAX_PROJECTS_PER_ACCOUNT,
      maxScenariosPerProject: MAX_SCENARIOS_PER_PROJECT,
      maxManualCheckRunsPerHour: MAX_MANUAL_CHECK_RUNS_PER_HOUR,
      maxManualScenarioRunsPerHour: MAX_MANUAL_SCENARIO_RUNS_PER_HOUR
    }).toEqual({
      minScanIntervalMinutes: readApiLimit("MIN_SCAN_INTERVAL_MINUTES"),
      maxProjectsPerAccount: readApiLimit("MAX_PROJECTS_PER_USER"),
      maxScenariosPerProject: readApiLimit("MAX_SCENARIOS_PER_PROJECT"),
      maxManualCheckRunsPerHour: readApiLimit("MAX_MANUAL_CHECK_RUNS_PER_HOUR"),
      maxManualScenarioRunsPerHour: readApiLimit("MAX_MANUAL_SCENARIO_RUNS_PER_HOUR")
    });
  });
});

describe("parseScanIntervalMinutes", () => {
  it.each([
    ["30", 30],
    ["60", 60],
    ["43200", 43_200],
    [" 45 ", 45]
  ])("accepts %j", (value, expected) => {
    expect(parseScanIntervalMinutes(value)).toBe(expected);
  });

  it.each(["29", "1", "0", "-30", "43201", "30.5", "", "   ", "abc", "30분"])(
    "rejects %j",
    (value) => {
      expect(parseScanIntervalMinutes(value)).toBeNull();
    }
  );
});
