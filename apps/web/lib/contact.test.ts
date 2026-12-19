import { describe, expect, it } from "vitest";
import { CONTACT_EMAIL } from "./contact";

describe("CONTACT_EMAIL", () => {
  // 개인정보 안내는 "계정 삭제는 이 주소로 요청하라"고 약속한다. 주소가 비어 있으면
  // 그 약속을 지킬 길이 없으므로, 비어 있는 채로는 병합되지 않게 여기서 막는다.
  it("is an address a person can write to", () => {
    expect(CONTACT_EMAIL).toMatch(/^[^\s@]+@[^\s@]+\.[^\s@]+$/);
  });
});
