"use client";

import { useRouter } from "next/navigation";
import { FormEvent, useCallback, useEffect, useState } from "react";
import {
  createProject,
  createProjectApiToken,
  deleteProject,
  fetchProject,
  fetchProjectApiTokens,
  fetchProjectVerification,
  revokeProjectApiToken,
  updateProject,
  verifyProjectDomain,
  type IssuedProjectApiToken,
  type Project,
  type ProjectApiToken,
  type ProjectEnvironment,
  type ProjectPayload,
  type ProjectVerification,
  type ScoringPreset
} from "@/lib/api";
import { hasSession, notifySessionChanged } from "@/lib/auth";
import { formatNullableDateTime } from "@/lib/format";
import {
  MAX_PROJECTS_PER_ACCOUNT,
  MAX_SCAN_INTERVAL_MINUTES,
  MIN_SCAN_INTERVAL_MINUTES,
  parseScanIntervalMinutes
} from "@/lib/limits";
import { isHttpUrl, movesToAnotherHost, normalizeServiceUrl } from "@/lib/serviceUrl";
import { LoginRequiredNotice, Metric, Notice } from "@/components/ui";

type ProjectFormMode = "create" | "edit";

type ProjectFormState = {
  name: string;
  serviceUrl: string;
  description: string;
  environment: ProjectEnvironment;
  scoringPreset: ScoringPreset;
  scanIntervalMinutes: string;
  scheduledScansEnabled: boolean;
  scheduledScenariosEnabled: boolean;
  responseTimeThresholdMs: string;
  qualityScoreThreshold: string;
};

type LoadState = "checking-auth" | "loading" | "ready" | "unauthorized" | "not-found" | "unavailable";
type SubmitState =
  | "idle"
  | "submitting"
  | "success"
  | "verification-reset"
  | "invalid"
  | "limit-reached"
  | "unauthorized"
  | "not-found"
  | "unavailable";
type VerificationState = "idle" | "loading" | "success" | "unauthorized" | "not-found" | "unavailable";
type VerifyActionState =
  | "idle"
  | "verifying"
  | "success"
  | "verification-failed"
  | "unauthorized"
  | "not-found"
  | "unavailable";

const initialForm: ProjectFormState = {
  name: "",
  serviceUrl: "",
  description: "",
  environment: "development",
  scoringPreset: "service",
  scanIntervalMinutes: "60",
  scheduledScansEnabled: false,
  scheduledScenariosEnabled: false,
  responseTimeThresholdMs: "2000",
  qualityScoreThreshold: "80"
};

type ScoringPresetWeight = {
  label: string;
  shortLabel: string;
  weight: number;
};

type ScoringPresetOption = {
  value: ScoringPreset;
  title: string;
  badge?: string;
  description: string;
  weights: ScoringPresetWeight[];
};

// 백엔드 SCORING_PRESETS(score_results.py)와 동일한 값의 표시용 사본.
const SCORING_PRESET_OPTIONS: ScoringPresetOption[] = [
  {
    value: "service",
    title: "서비스형",
    badge: "기본",
    description: "로그인·거래 등 핵심 흐름이 있는 웹 서비스",
    weights: [
      { label: "기능 안정성", shortLabel: "기능", weight: 30 },
      { label: "가용성", shortLabel: "가용", weight: 25 },
      { label: "웹 성능", shortLabel: "성능", weight: 20 },
      { label: "접근성", shortLabel: "접근", weight: 10 },
      { label: "회귀 안정성", shortLabel: "회귀", weight: 10 },
      { label: "SEO/기본 품질", shortLabel: "SEO", weight: 5 }
    ]
  },
  {
    value: "content",
    title: "콘텐츠형",
    description: "블로그·문서·마케팅 — 검색 유입과 로딩이 핵심",
    weights: [
      { label: "웹 성능", shortLabel: "성능", weight: 30 },
      { label: "가용성", shortLabel: "가용", weight: 25 },
      { label: "기능 안정성", shortLabel: "기능", weight: 15 },
      { label: "SEO/기본 품질", shortLabel: "SEO", weight: 15 },
      { label: "접근성", shortLabel: "접근", weight: 10 },
      { label: "회귀 안정성", shortLabel: "회귀", weight: 5 }
    ]
  },
  {
    value: "internal",
    title: "내부 도구형",
    description: "어드민·백오피스 — 검색엔진 무관, 동작이 전부",
    weights: [
      { label: "기능 안정성", shortLabel: "기능", weight: 40 },
      { label: "가용성", shortLabel: "가용", weight: 30 },
      { label: "웹 성능", shortLabel: "성능", weight: 15 },
      { label: "접근성", shortLabel: "접근", weight: 10 },
      { label: "회귀 안정성", shortLabel: "회귀", weight: 5 },
      { label: "SEO/기본 품질", shortLabel: "SEO", weight: 0 }
    ]
  }
];

export function ProjectFormPageClient({
  mode,
  projectId
}: {
  mode: ProjectFormMode;
  projectId?: string;
}) {
  const router = useRouter();
  const [project, setProject] = useState<Project | null>(null);
  const [form, setForm] = useState<ProjectFormState>(initialForm);
  const [loadState, setLoadState] = useState<LoadState>("checking-auth");
  const [submitState, setSubmitState] = useState<SubmitState>("idle");
  const [submitMessage, setSubmitMessage] = useState<string | null>(null);
  const [verification, setVerification] = useState<ProjectVerification | null>(null);
  const [verificationState, setVerificationState] = useState<VerificationState>("idle");
  const [verifyActionState, setVerifyActionState] = useState<VerifyActionState>("idle");
  const [deleteConfirmName, setDeleteConfirmName] = useState("");
  const [isDeleting, setIsDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const loadVerification = useCallback(async (targetProjectId: string) => {
    setVerificationState("loading");
    const result = await fetchProjectVerification({
      projectId: targetProjectId
    });

    if (result.state !== "success") {
      setVerification(null);
      setVerificationState(result.state);
      return;
    }

    setVerification(result.verification);
    setVerificationState("success");
  }, []);

  const loadProject = useCallback(
    async () => {
      if (!projectId) {
        setLoadState("not-found");
        return;
      }

      setLoadState("loading");
      const result = await fetchProject({
        projectId
      });

      if (result.state !== "success") {
        if (result.state === "unauthorized") {
          notifySessionChanged();
        }

        setProject(null);
        setLoadState(result.state);
        return;
      }

      setProject(result.project);
      setForm(formFromProject(result.project));
      setLoadState("ready");
      await loadVerification(result.project.id);
    },
    [loadVerification, projectId]
  );

  useEffect(() => {
    queueMicrotask(() => {
      if (!hasSession()) {
        setLoadState("unauthorized");
        return;
      }

      if (mode === "create") {
        setLoadState("ready");
        return;
      }

      void loadProject();
    });
  }, [loadProject, mode]);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSubmitMessage(null);

    const payloadResult = buildProjectPayload(form);
    if (!payloadResult.ok) {
      setSubmitState("invalid");
      setSubmitMessage(payloadResult.message);
      return;
    }

    if (!hasSession()) {
      setSubmitState("unauthorized");
      setSubmitMessage("로그인 세션이 없습니다. 다시 로그인하세요.");
      return;
    }

    setSubmitState("submitting");
    const result =
      mode === "create"
        ? await createProject({
            payload: payloadResult.payload
          })
        : await updateProject({
            projectId: projectId ?? "",
            payload: payloadResult.payload
          });

    if (result.state !== "success") {
      if (result.state === "unauthorized") {
        notifySessionChanged();
      }

      setSubmitState(result.state);
      setSubmitMessage(projectMutationMessage[result.state]);
      return;
    }

    setProject(result.project);
    setForm(formFromProject(result.project));

    // 호스트가 바뀌면 서버가 도메인 인증을 초기화한다. 그때는 대시보드로 보내지 않고,
    // 인증 패널이 있는 이 화면에서 다음 행동을 안내한다.
    if (mode === "edit" && project?.is_verified && !result.project.is_verified) {
      setSubmitState("verification-reset");
      setSubmitMessage(VERIFICATION_RESET_MESSAGE);
      setVerifyActionState("idle");
      await loadVerification(result.project.id);
      return;
    }

    setSubmitState("success");
    setSubmitMessage(
      mode === "create"
        ? "프로젝트를 생성했습니다. 도메인 인증 안내로 이동합니다."
        : "프로젝트 설정을 저장했습니다. 대시보드로 이동합니다."
    );

    if (mode === "create") {
      router.replace(`/projects/${result.project.id}/settings`);
      return;
    }

    router.replace("/dashboard");
  }

  async function handleVerifyProject() {
    if (!project || !hasSession()) {
      setVerifyActionState("unauthorized");
      return;
    }

    setVerifyActionState("verifying");
    const result = await verifyProjectDomain({
      projectId: project.id,
    });

    if (result.state !== "success") {
      if (result.state === "unauthorized") {
        notifySessionChanged();
      }

      setVerifyActionState(result.state);
      return;
    }

    setVerification(result.verification);
    setVerificationState("success");
    setVerifyActionState("success");
    if (result.verification.is_verified) {
      // 다시 인증됐으면 "인증이 초기화되었습니다 … 검사는 실행되지 않습니다" 안내는
      // 더 이상 사실이 아니다. 다른 저장 결과 메시지는 건드리지 않는다.
      setSubmitState((current) => (current === "verification-reset" ? "idle" : current));
      setSubmitMessage((current) =>
        current === VERIFICATION_RESET_MESSAGE ? null : current
      );
    }
    setProject((currentProject) =>
      currentProject
        ? {
            ...currentProject,
            is_verified: result.verification.is_verified
          }
        : currentProject
    );
  }

  async function handleDeleteProject() {
    if (!project || isDeleting) {
      return;
    }

    if (!hasSession()) {
      setDeleteError("로그인 세션이 없습니다. 다시 로그인하세요.");
      return;
    }

    if (deleteConfirmName.trim() !== project.name) {
      setDeleteError("확인을 위해 프로젝트 이름을 정확히 입력하세요.");
      return;
    }

    setIsDeleting(true);
    setDeleteError(null);
    const result = await deleteProject({
      projectId: project.id,
    });

    if (result.state === "success") {
      router.replace("/dashboard");
      return;
    }

    if (result.state === "unauthorized") {
      notifySessionChanged();
      setDeleteError("로그인 세션이 만료되었습니다. 다시 로그인하세요.");
    } else if (result.state === "not-found") {
      setDeleteError("프로젝트를 찾을 수 없습니다. 이미 삭제되었을 수 있습니다.");
    } else {
      setDeleteError("삭제 요청이 실패했습니다. API 서버 상태를 확인하세요.");
    }

    setIsDeleting(false);
  }

  const title = mode === "create" ? "프로젝트 생성" : "프로젝트 설정";
  const subtitle =
    mode === "create"
      ? "서비스 URL과 검사 기준을 등록합니다. 생성 후 HTML meta 태그 기반 도메인 인증 안내로 이동합니다."
      : "서비스 URL, 환경, 검사 기준을 수정하고 도메인 인증 상태를 확인합니다.";

  return (
    <main>
      <section className="mx-auto flex w-full max-w-6xl flex-col gap-8 px-6 py-12">
        <div>
          <p className="text-sm font-semibold uppercase tracking-[0.32em] text-cyan-700 dark:text-cyan-400">
            AIM 프로젝트 관리
          </p>
          <h1 className="mt-4 text-4xl font-bold tracking-tight sm:text-6xl">{title}</h1>
          <p className="mt-6 max-w-3xl text-lg leading-8 text-slate-600 dark:text-slate-300">{subtitle}</p>
        </div>

        <LoadStateNotice loadState={loadState} />

        {loadState === "ready" && (
          <div className="grid gap-6 lg:grid-cols-[1fr_420px]">
            <ProjectForm
              form={form}
              mode={mode}
              onChange={setForm}
              onSubmit={handleSubmit}
              submitMessage={submitMessage}
              submitState={submitState}
              verifiedServiceUrl={
                mode === "edit" && project?.is_verified ? project.service_url : null
              }
            />

            {mode === "edit" && project ? (
              <div className="flex flex-col gap-6">
                <VerificationPanel
                  onVerify={handleVerifyProject}
                  project={project}
                  verification={verification}
                  verificationState={verificationState}
                  verifyActionState={verifyActionState}
                />
                <DeployTokenPanel projectId={project.id} />
                <DangerZone
                  onDelete={() => void handleDeleteProject()}
                  deleteConfirmName={deleteConfirmName}
                  deleteError={deleteError}
                  isDeleting={isDeleting}
                  onChangeConfirmName={setDeleteConfirmName}
                  projectName={project.name}
                />
              </div>
            ) : (
              <CreationGuide />
            )}
          </div>
        )}
      </section>
    </main>
  );
}

function DangerZone({
  deleteConfirmName,
  deleteError,
  isDeleting,
  onChangeConfirmName,
  onDelete,
  projectName
}: {
  deleteConfirmName: string;
  deleteError: string | null;
  isDeleting: boolean;
  onChangeConfirmName: (value: string) => void;
  onDelete: () => void;
  projectName: string;
}) {
  const isConfirmed = deleteConfirmName.trim() === projectName;

  return (
    <aside className="rounded-3xl border border-rose-200 dark:border-rose-900 bg-rose-50/60 dark:bg-rose-950/40 p-6">
      <h2 className="text-2xl font-bold text-rose-800 dark:text-rose-300">프로젝트 삭제</h2>
      <p className="mt-2 text-sm leading-6 text-slate-500 dark:text-slate-400">
        프로젝트와 검사, 시나리오, 산출물 메타데이터, 알림 기록이 모두 삭제되며 되돌릴
        수 없습니다.
      </p>

      <label className="mt-5 block" htmlFor="delete_confirm_name">
        <span className="text-sm font-semibold text-slate-600 dark:text-slate-300">
          확인을 위해 프로젝트 이름(<span className="text-rose-700 dark:text-rose-300">{projectName}</span>)을
          입력하세요
        </span>
        <input
          className="mt-2 w-full rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 px-4 py-3 text-sm text-slate-900 dark:text-white outline-none ring-rose-300/0 transition placeholder:text-slate-400 dark:placeholder:text-slate-500 focus:border-rose-500 focus:ring-4 focus:ring-rose-500/20"
          id="delete_confirm_name"
          onChange={(event) => onChangeConfirmName(event.target.value)}
          placeholder={projectName}
          value={deleteConfirmName}
        />
      </label>

      <button
        className="mt-4 w-full rounded-2xl border border-rose-300 dark:border-rose-800 bg-rose-50 dark:bg-rose-950 px-5 py-3 text-sm font-bold text-rose-800 dark:text-rose-300 transition hover:border-rose-500 hover:bg-rose-100 dark:hover:bg-rose-900/60 disabled:cursor-not-allowed disabled:opacity-50"
        disabled={!isConfirmed || isDeleting}
        onClick={onDelete}
        type="button"
      >
        {isDeleting ? "삭제 중" : "이 프로젝트를 영구 삭제"}
      </button>

      {deleteError && (
        <p className="mt-4 rounded-2xl border border-rose-200 dark:border-rose-900 bg-rose-50 dark:bg-rose-950 p-4 text-sm leading-6 text-rose-800 dark:text-rose-300">
          {deleteError}
        </p>
      )}
    </aside>
  );
}

function ProjectForm({
  form,
  mode,
  onChange,
  onSubmit,
  submitMessage,
  submitState,
  verifiedServiceUrl
}: {
  form: ProjectFormState;
  mode: ProjectFormMode;
  onChange: (form: ProjectFormState) => void;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
  submitMessage: string | null;
  submitState: SubmitState;
  /** 지금 인증된 프로젝트의 저장된 서비스 URL. 인증 전이거나 새로 만드는 중이면 null. */
  verifiedServiceUrl: string | null;
}) {
  // 도메인 인증은 호스트 단위다 — 저장하기 전에, 이 변경이 인증을 푼다는 것을 알린다.
  const resetsVerification =
    verifiedServiceUrl !== null && movesToAnotherHost(verifiedServiceUrl, form.serviceUrl);

  return (
    <form
      className="rounded-3xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-6 shadow-2xl shadow-slate-200/60 dark:shadow-black/40"
      onSubmit={onSubmit}
    >
      <div>
        <h2 className="text-2xl font-bold text-slate-900 dark:text-white">
          {mode === "create" ? "새 프로젝트 정보" : "프로젝트 정보"}
        </h2>
        <p className="mt-2 text-sm leading-6 text-slate-500 dark:text-slate-400">
          외부에서 접근 가능한 서비스 주소를 입력하세요. localhost나 사설 IP 같은 내부
          주소는 등록할 수 없습니다.
        </p>
      </div>

      <div className="mt-6 grid gap-4">
        <TextField
          label="프로젝트 이름"
          name="name"
          onChange={(value) => onChange({ ...form, name: value })}
          placeholder="AIM Website"
          required
          value={form.name}
        />
        <TextField
          hint={
            verifiedServiceUrl === null
              ? undefined
              : resetsVerification
                ? "호스트가 바뀝니다. 저장하면 도메인 인증이 초기화되고, 새 주소에서 다시 인증할 때까지 검사가 멈춥니다."
                : null
          }
          label="서비스 URL"
          name="service_url"
          onChange={(value) => onChange({ ...form, serviceUrl: value })}
          placeholder="https://example.com"
          required
          value={form.serviceUrl}
        />

        <label className="block" htmlFor="environment">
          <span className="text-sm font-semibold text-slate-600 dark:text-slate-300">환경</span>
          <select
            className="mt-2 w-full rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 px-4 py-3 text-sm text-slate-900 dark:text-white outline-none ring-cyan-300/0 transition focus:border-cyan-500 focus:ring-4 focus:ring-cyan-500/20"
            id="environment"
            onChange={(event) =>
              onChange({
                ...form,
                environment: event.target.value as ProjectEnvironment
              })
            }
            value={form.environment}
          >
            <option value="development">개발</option>
            <option value="staging">스테이징</option>
            <option value="production">운영</option>
          </select>
        </label>

        <label className="block" htmlFor="description">
          <span className="text-sm font-semibold text-slate-600 dark:text-slate-300">설명</span>
          <textarea
            className="mt-2 min-h-28 w-full rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 px-4 py-3 text-sm text-slate-900 dark:text-white outline-none ring-cyan-300/0 transition placeholder:text-slate-400 dark:placeholder:text-slate-500 focus:border-cyan-500 focus:ring-4 focus:ring-cyan-500/20"
            id="description"
            maxLength={1000}
            onChange={(event) => onChange({ ...form, description: event.target.value })}
            placeholder="서비스 목적이나 운영 환경을 적어두면 이후 결과 해석에 도움이 됩니다."
            value={form.description}
          />
        </label>

        <ScoringPresetField
          onChange={(value) => onChange({ ...form, scoringPreset: value })}
          selected={form.scoringPreset}
        />

        <div className="grid gap-4 md:grid-cols-3">
          <TextField
            label={`검사 주기 (${MIN_SCAN_INTERVAL_MINUTES}분 이상)`}
            min={MIN_SCAN_INTERVAL_MINUTES}
            name="scan_interval_minutes"
            onChange={(value) => onChange({ ...form, scanIntervalMinutes: value })}
            placeholder="60"
            suffix="분"
            type="number"
            value={form.scanIntervalMinutes}
          />
          <TextField
            label="응답 임계값"
            name="response_time_threshold_ms"
            onChange={(value) => onChange({ ...form, responseTimeThresholdMs: value })}
            placeholder="2000"
            suffix="ms"
            type="number"
            value={form.responseTimeThresholdMs}
          />
          <TextField
            label="품질 임계값"
            name="quality_score_threshold"
            onChange={(value) => onChange({ ...form, qualityScoreThreshold: value })}
            placeholder="80"
            suffix="점"
            type="number"
            value={form.qualityScoreThreshold}
          />
        </div>

        <label
          className="flex items-start gap-3 rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-4"
          htmlFor="scheduled_scans_enabled"
        >
          <input
            checked={form.scheduledScansEnabled}
            className="mt-1 h-4 w-4 accent-cyan-600"
            id="scheduled_scans_enabled"
            name="scheduled_scans_enabled"
            onChange={(event) =>
              onChange({ ...form, scheduledScansEnabled: event.target.checked })
            }
            type="checkbox"
          />
          <span>
            <span className="block text-sm font-semibold text-slate-700 dark:text-slate-200">정기 검사 사용</span>
            <span className="mt-1 block text-xs leading-5 text-slate-500 dark:text-slate-400">
              체크하면 인증된 상태에서 위 검사 주기로 자동 검사합니다. 기본은 수동 검사
              전용입니다.
            </span>
          </span>
        </label>

        <label
          className="flex items-start gap-3 rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-4"
          htmlFor="scheduled_scenarios_enabled"
        >
          <input
            aria-describedby="scheduled_scenarios_enabled_help"
            checked={form.scheduledScansEnabled && form.scheduledScenariosEnabled}
            className="mt-1 h-4 w-4 accent-cyan-600"
            disabled={!form.scheduledScansEnabled}
            id="scheduled_scenarios_enabled"
            name="scheduled_scenarios_enabled"
            onChange={(event) =>
              onChange({ ...form, scheduledScenariosEnabled: event.target.checked })
            }
            type="checkbox"
          />
          <span>
            {/* 고를 수 없을 때 제목만 흐리게 한다 — 아래 설명은 왜 못 고르는지 알려 주므로 읽혀야 한다. */}
            <span
              className={`block text-sm font-semibold text-slate-700 dark:text-slate-200 ${
                form.scheduledScansEnabled ? "" : "opacity-60"
              }`}
            >
              정기 검사에 시나리오 포함
            </span>
            <span
              className="mt-1 block text-xs leading-5 text-slate-500 dark:text-slate-400"
              id="scheduled_scenarios_enabled_help"
            >
              {form.scheduledScansEnabled
                ? "체크하면 정기 검사마다 활성 시나리오도 함께 실행합니다. 페이지 이동 주소가 모두 서비스 URL과 같은 호스트인 시나리오만 포함됩니다. 기본은 배포·수동 검사에서만 실행합니다."
                : "정기 검사 사용을 켜면 선택할 수 있습니다."}
            </span>
          </span>
        </label>
      </div>

      <button
        className="mt-6 w-full rounded-2xl bg-cyan-700 px-5 py-3 text-sm font-bold text-white transition hover:bg-cyan-600 disabled:cursor-not-allowed disabled:opacity-50"
        disabled={submitState === "submitting"}
        type="submit"
      >
        {submitState === "submitting"
          ? "저장 중"
          : mode === "create"
            ? "프로젝트 생성"
            : "프로젝트 저장"}
      </button>

      {/* 저장 결과는 화면을 보지 않는 사용자에게도 전해져야 한다. 내용이 없을 때도
          영역을 남겨 둔다 — 메시지가 나타나는 순간을 스크린 리더가 읽으려면 알림
          영역이 먼저 있어야 한다. */}
      <div role="status">
        {submitMessage && (
          <StatusMessage
            message={submitMessage}
            tone={
              submitState === "success"
                ? "success"
                : submitState === "verification-reset"
                  ? "warning"
                  : "danger"
            }
          />
        )}
      </div>
    </form>
  );
}

function VerificationPanel({
  onVerify,
  project,
  verification,
  verificationState,
  verifyActionState
}: {
  onVerify: () => void;
  project: Project;
  verification: ProjectVerification | null;
  verificationState: VerificationState;
  verifyActionState: VerifyActionState;
}) {
  return (
    <aside className="rounded-3xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-6 shadow-2xl shadow-slate-200/60 dark:shadow-black/40">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-2xl font-bold text-slate-900 dark:text-white">도메인 인증</h2>
          <p className="mt-2 text-sm leading-6 text-slate-500 dark:text-slate-400">
            정기 검사를 안전하게 실행하기 전, 대상 서비스를 제어할 수 있는지 확인합니다.
          </p>
        </div>
        <span
          className={`rounded-full px-3 py-1 text-xs font-bold ring-1 ${
            project.is_verified
              ? "bg-emerald-50 dark:bg-emerald-950 text-emerald-700 dark:text-emerald-400 ring-emerald-200 dark:ring-emerald-900"
              : "bg-amber-50 dark:bg-amber-950 text-amber-700 dark:text-amber-300 ring-amber-200 dark:ring-amber-900"
          }`}
        >
          {project.is_verified ? "인증됨" : "미인증"}
        </span>
      </div>

      <div className="mt-6 space-y-4">
        <VerificationContent verification={verification} verificationState={verificationState} />

        <button
          className="w-full rounded-2xl bg-cyan-700 px-5 py-3 text-sm font-bold text-white transition hover:bg-cyan-600 disabled:cursor-not-allowed disabled:opacity-50"
          disabled={verificationState !== "success" || verifyActionState === "verifying"}
          onClick={onVerify}
          type="button"
        >
          {verifyActionState === "verifying" ? "확인 중" : "Meta 태그 확인"}
        </button>

        <VerifyActionNotice verifyActionState={verifyActionState} />
      </div>
    </aside>
  );
}

function VerificationContent({
  verification,
  verificationState
}: {
  verification: ProjectVerification | null;
  verificationState: VerificationState;
}) {
  if (verificationState === "loading" || verificationState === "idle") {
    return <Notice description="인증 토큰을 불러오는 중입니다." title="확인 준비 중" />;
  }

  if (verificationState === "unauthorized") {
    return (
      <Notice
        description="로그인 세션이 만료되었습니다. 다시 로그인한 뒤 시도하세요."
        title="인증 실패"
        tone="danger"
      />
    );
  }

  if (verificationState === "not-found") {
    return (
      <Notice
        description="프로젝트를 찾을 수 없습니다. 대시보드에서 다시 접근하세요."
        title="프로젝트 없음"
        tone="danger"
      />
    );
  }

  if (verificationState === "unavailable" || !verification) {
    return (
      <Notice
        description="인증 정보를 불러오지 못했습니다. 잠시 후 다시 시도하세요."
        title="인증 정보 요청 실패"
        tone="danger"
      />
    );
  }

  return (
    <div className="space-y-4">
      <Notice
        description="아래 meta 태그를 대상 서비스의 HTML head에 추가하고 배포한 뒤 확인 버튼을 누르세요."
        title={verification.is_verified ? "도메인 인증 완료" : "Meta 태그 설치 필요"}
        tone={verification.is_verified ? "success" : "info"}
      />

      <div>
        <p className="text-xs font-semibold uppercase tracking-[0.18em] text-slate-400 dark:text-slate-500">
          Meta 태그
        </p>
        <pre className="mt-2 overflow-x-auto rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-4 text-xs leading-6 text-cyan-700 dark:text-cyan-400">
          {verification.meta_tag}
        </pre>
      </div>

      <dl className="grid gap-3 text-sm">
        <Metric label="인증 시각" value={formatNullableDateTime(verification.verified_at)} />
      </dl>
    </div>
  );
}

function CreationGuide() {
  return (
    <aside className="rounded-3xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-6 shadow-2xl shadow-slate-200/60 dark:shadow-black/40">
      <h2 className="text-2xl font-bold text-slate-900 dark:text-white">생성 후 다음 단계</h2>
      <ol className="mt-4 list-decimal space-y-3 pl-5 text-sm leading-6 text-slate-500 dark:text-slate-400">
        <li>프로젝트 생성이 완료되면 설정 화면으로 이동합니다.</li>
        <li>AIM이 생성한 HTML meta 태그를 대상 서비스의 head에 추가합니다.</li>
        <li>배포 후 Meta 태그 확인 버튼으로 도메인 소유권을 검증합니다.</li>
        <li>인증된 프로젝트부터 정기 검사 대상이 됩니다.</li>
      </ol>
    </aside>
  );
}

type DeployTokenListState = "loading" | "ready" | "unauthorized" | "unavailable";

const deployTokenErrorMessage: Record<"unauthorized" | "not-found" | "unavailable", string> = {
  unauthorized: "로그인 세션이 만료되었습니다. 다시 로그인한 뒤 시도하세요.",
  "not-found": "프로젝트 또는 토큰을 찾을 수 없습니다. 목록을 다시 조회하세요.",
  unavailable: "토큰 요청에 실패했습니다. 잠시 후 다시 시도하세요."
};

function DeployTokenPanel({ projectId }: { projectId: string }) {
  const [listState, setListState] = useState<DeployTokenListState>("loading");
  const [tokens, setTokens] = useState<ProjectApiToken[]>([]);
  const [tokenName, setTokenName] = useState("");
  const [isCreating, setIsCreating] = useState(false);
  const [issuedToken, setIssuedToken] = useState<IssuedProjectApiToken | null>(null);
  const [copied, setCopied] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [revokingTokenId, setRevokingTokenId] = useState<string | null>(null);

  const loadTokens = useCallback(async () => {
    if (!hasSession()) {
      setListState("unauthorized");
      return;
    }

    const result = await fetchProjectApiTokens({ projectId });

    if (result.state === "success") {
      setTokens(result.tokens);
      setListState("ready");
      return;
    }

    setListState(result.state === "unauthorized" ? "unauthorized" : "unavailable");
  }, [projectId]);

  useEffect(() => {
    queueMicrotask(() => {
      void loadTokens();
    });
  }, [loadTokens]);

  async function handleCreate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = tokenName.trim();

    if (!hasSession() || !name || isCreating) {
      return;
    }

    setIsCreating(true);
    setActionError(null);
    setCopied(false);
    const result = await createProjectApiToken({ projectId, name });

    if (result.state === "success") {
      setIssuedToken(result.token);
      setTokenName("");
      await loadTokens();
    } else {
      setActionError(deployTokenErrorMessage[result.state]);
    }

    setIsCreating(false);
  }

  async function handleRevoke(tokenId: string) {
    if (!hasSession() || revokingTokenId !== null) {
      return;
    }

    setRevokingTokenId(tokenId);
    setActionError(null);
    const result = await revokeProjectApiToken({ projectId, tokenId });

    if (result.state === "success") {
      if (issuedToken?.id === tokenId) {
        setIssuedToken(null);
      }
      await loadTokens();
    } else {
      setActionError(deployTokenErrorMessage[result.state]);
    }

    setRevokingTokenId(null);
  }

  async function handleCopyIssuedToken() {
    if (!issuedToken) {
      return;
    }

    try {
      await navigator.clipboard.writeText(issuedToken.token);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  return (
    <aside className="rounded-3xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 p-6 shadow-2xl shadow-slate-200/60 dark:shadow-black/40">
      <h2 className="text-2xl font-bold text-slate-900 dark:text-white">배포 훅 토큰</h2>
      <p className="mt-2 text-sm leading-6 text-slate-500 dark:text-slate-400">
        CI가 배포 직후 검사를 자동 시작할 때 사용하는 프로젝트 전용 토큰입니다. 발급된
        토큰으로 배포 훅(<span className="font-mono text-xs">/hooks/…/check-runs</span>)만
        호출할 수 있습니다.
      </p>

      <form className="mt-5 flex flex-wrap items-center gap-2" onSubmit={handleCreate}>
        <input
          className="min-w-0 flex-1 rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 px-4 py-3 text-sm text-slate-900 dark:text-white outline-none ring-cyan-300/0 transition placeholder:text-slate-400 dark:placeholder:text-slate-500 focus:border-cyan-500 focus:ring-4 focus:ring-cyan-500/20"
          maxLength={80}
          onChange={(event) => setTokenName(event.target.value)}
          placeholder="토큰 이름 (예: github-actions)"
          value={tokenName}
        />
        <button
          className="rounded-2xl bg-cyan-700 px-4 py-3 text-sm font-bold text-white transition hover:bg-cyan-600 disabled:cursor-not-allowed disabled:opacity-50"
          disabled={isCreating || !tokenName.trim()}
          type="submit"
        >
          {isCreating ? "발급 중" : "토큰 발급"}
        </button>
      </form>

      {issuedToken && (
        <div className="mt-4 rounded-2xl border border-emerald-200 dark:border-emerald-900 bg-emerald-50 dark:bg-emerald-950 p-4">
          <p className="text-sm font-semibold text-emerald-800 dark:text-emerald-300">
            토큰이 발급되었습니다 — 지금만 표시됩니다
          </p>
          <p className="mt-2 break-all rounded-xl bg-white dark:bg-slate-900 p-3 font-mono text-xs text-slate-800 dark:text-slate-100 ring-1 ring-emerald-200 dark:ring-emerald-900">
            {issuedToken.token}
          </p>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <button
              className="rounded-xl bg-emerald-600 px-3 py-2 text-xs font-bold text-white transition hover:bg-emerald-500"
              onClick={() => void handleCopyIssuedToken()}
              type="button"
            >
              {copied ? "복사됨" : "복사"}
            </button>
            <p className="text-xs text-emerald-800 dark:text-emerald-300 opacity-80">
              CI 시크릿에 저장하세요. 이 화면을 벗어나면 다시 볼 수 없습니다.
            </p>
          </div>
        </div>
      )}

      {actionError && (
        <p className="mt-4 rounded-2xl border border-rose-200 dark:border-rose-900 bg-rose-50 dark:bg-rose-950 p-3 text-sm text-rose-800 dark:text-rose-300">
          {actionError}
        </p>
      )}

      <div className="mt-5">
        <DeployTokenList
          listState={listState}
          onRevoke={(tokenId) => void handleRevoke(tokenId)}
          revokingTokenId={revokingTokenId}
          tokens={tokens}
        />
      </div>
    </aside>
  );
}

function DeployTokenList({
  listState,
  onRevoke,
  revokingTokenId,
  tokens
}: {
  listState: DeployTokenListState;
  onRevoke: (tokenId: string) => void;
  revokingTokenId: string | null;
  tokens: ProjectApiToken[];
}) {
  if (listState === "loading") {
    return <p className="text-sm text-slate-500 dark:text-slate-400">토큰 목록을 불러오는 중입니다.</p>;
  }

  if (listState === "unauthorized") {
    return (
      <p className="text-sm text-slate-500 dark:text-slate-400">
        로그인 세션이 만료되어 토큰 목록을 불러올 수 없습니다.
      </p>
    );
  }

  if (listState === "unavailable") {
    return (
      <p className="text-sm text-rose-800 dark:text-rose-300">토큰 목록을 불러오지 못했습니다. 잠시 후 다시 시도하세요.</p>
    );
  }

  if (tokens.length === 0) {
    return <p className="text-sm text-slate-500 dark:text-slate-400">발급된 토큰이 없습니다.</p>;
  }

  return (
    <ul className="grid gap-3">
      {tokens.map((token) => {
        const isRevoked = token.revoked_at !== null;

        return (
          <li
            className="rounded-2xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-800/50 p-4 text-sm text-slate-600 dark:text-slate-300"
            key={token.id}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="font-semibold text-slate-900 dark:text-white">{token.name}</p>
              {isRevoked ? (
                <span className="rounded-full bg-slate-200 dark:bg-slate-700 px-3 py-1 text-xs font-bold text-slate-600 dark:text-slate-300 ring-1 ring-slate-200 dark:ring-slate-700">
                  폐기됨
                </span>
              ) : (
                <button
                  className="rounded-xl border border-rose-200 dark:border-rose-900 px-3 py-1.5 text-xs font-bold text-rose-800 dark:text-rose-300 transition hover:border-rose-400 hover:bg-rose-50 dark:hover:bg-rose-950 disabled:cursor-not-allowed disabled:opacity-50"
                  disabled={revokingTokenId !== null}
                  onClick={() => onRevoke(token.id)}
                  type="button"
                >
                  {revokingTokenId === token.id ? "폐기 중" : "폐기"}
                </button>
              )}
            </div>
            <dl className="mt-3 grid gap-3 sm:grid-cols-2">
              <Metric label="생성 시각" value={formatNullableDateTime(token.created_at)} />
              <Metric label="마지막 사용" value={formatNullableDateTime(token.last_used_at)} />
            </dl>
          </li>
        );
      })}
    </ul>
  );
}

function LoadStateNotice({ loadState }: { loadState: LoadState }) {
  if (loadState === "ready") {
    return null;
  }

  if (loadState === "checking-auth" || loadState === "loading") {
    return <Notice description="로그인 세션과 프로젝트 정보를 확인하는 중입니다." title="불러오는 중" />;
  }

  if (loadState === "unauthorized") {
    return <LoginRequiredNotice />;
  }

  if (loadState === "not-found") {
    return (
      <Notice
        description="요청한 프로젝트를 찾을 수 없습니다. 대시보드에서 다시 선택하세요."
        title="프로젝트 없음"
        tone="danger"
      />
    );
  }

  return (
    <Notice
      description="서버에 연결할 수 없습니다. 잠시 후 다시 시도하세요."
      title="프로젝트 요청 실패"
      tone="danger"
    />
  );
}

function VerifyActionNotice({ verifyActionState }: { verifyActionState: VerifyActionState }) {
  if (verifyActionState === "idle" || verifyActionState === "verifying") {
    return null;
  }

  if (verifyActionState === "success") {
    return (
      <StatusMessage
        message="Domain ownership이 확인되었습니다."
        tone="success"
      />
    );
  }

  if (verifyActionState === "verification-failed") {
    return (
      <StatusMessage
        message="Target service에서 AIM meta tag를 확인하지 못했습니다. 배포 상태와 service URL을 확인하세요."
        tone="danger"
      />
    );
  }

  return <StatusMessage message={verificationActionMessage[verifyActionState]} tone="danger" />;
}

function TextField({
  hint,
  label,
  min = 0,
  name,
  onChange,
  placeholder,
  required = false,
  suffix,
  type = "text",
  value
}: {
  /** 입력 아래에 띄우는 경고. null이면 알림 영역만 비워 두고, 생략하면 영역 자체가 없다. */
  hint?: string | null;
  label: string;
  /** 숫자 입력란이 받는 가장 작은 값. 브라우저가 제출 전에 이 값보다 작은 입력을 막는다. */
  min?: number;
  name: string;
  onChange: (value: string) => void;
  placeholder: string;
  required?: boolean;
  suffix?: string;
  type?: "number" | "text";
  value: string;
}) {
  const hintId = `${name}-hint`;

  return (
    <div>
      <label className="block" htmlFor={name}>
        <span className="text-sm font-semibold text-slate-600 dark:text-slate-300">{label}</span>
        <div className="mt-2 flex overflow-hidden rounded-2xl border border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 ring-cyan-300/0 transition focus-within:border-cyan-500 focus-within:ring-4 focus-within:ring-cyan-500/20">
          <input
            aria-describedby={hint ? hintId : undefined}
            className="min-w-0 flex-1 bg-transparent px-4 py-3 text-sm text-slate-900 dark:text-white outline-none placeholder:text-slate-400 dark:placeholder:text-slate-500"
            id={name}
            min={type === "number" ? min : undefined}
            onChange={(event) => onChange(event.target.value)}
            placeholder={placeholder}
            required={required}
            type={type}
            value={value}
          />
          {suffix && (
            <span className="border-l border-slate-200 dark:border-slate-800 px-3 py-3 text-xs font-bold uppercase tracking-[0.12em] text-slate-400 dark:text-slate-500">
              {suffix}
            </span>
          )}
        </div>
      </label>
      {hint !== undefined && (
        // 내용이 없을 때도 영역은 남겨 둔다 — 경고가 나타나는 순간을 스크린 리더가
        // 읽으려면 알림 영역이 먼저 있어야 한다.
        <p
          className={
            hint ? "mt-2 text-xs leading-5 text-amber-700 dark:text-amber-300" : "sr-only"
          }
          id={hintId}
          role="status"
        >
          {hint}
        </p>
      )}
    </div>
  );
}

function StatusMessage({
  message,
  tone
}: {
  message: string;
  tone: "success" | "warning" | "danger";
}) {
  return (
    <p
      className={`mt-4 rounded-2xl border p-4 text-sm leading-6 ${
        tone === "success"
          ? "border-emerald-200 dark:border-emerald-900 bg-emerald-50 dark:bg-emerald-950 text-emerald-800 dark:text-emerald-300"
          : tone === "warning"
            ? "border-amber-200 dark:border-amber-900 bg-amber-50 dark:bg-amber-950 text-amber-800 dark:text-amber-300"
            : "border-rose-200 dark:border-rose-900 bg-rose-50 dark:bg-rose-950 text-rose-800 dark:text-rose-300"
      }`}
    >
      {message}
    </p>
  );
}

function ScoringPresetField({
  onChange,
  selected
}: {
  onChange: (value: ScoringPreset) => void;
  selected: ScoringPreset;
}) {
  const selectedOption =
    SCORING_PRESET_OPTIONS.find((option) => option.value === selected) ??
    SCORING_PRESET_OPTIONS[0];

  return (
    <fieldset>
      <legend className="text-sm font-semibold text-slate-600 dark:text-slate-300">평가 기준 프리셋</legend>
      <p className="mt-1 text-xs leading-5 text-slate-500 dark:text-slate-400">
        서비스 성격에 맞는 프리셋을 고르면 카테고리 가중치가 달라집니다. 위험 게이트는
        유형과 무관하게 동일합니다.
      </p>

      <div className="mt-3 grid gap-3 md:grid-cols-3">
        {SCORING_PRESET_OPTIONS.map((option) => {
          const isSelected = option.value === selected;

          return (
            <label
              className={`cursor-pointer rounded-2xl border p-4 transition ${
                isSelected
                  ? "border-cyan-500 bg-cyan-50/40 dark:bg-cyan-950/50 ring-2 ring-cyan-500/20"
                  : "border-slate-200 dark:border-slate-800 bg-white dark:bg-slate-900 hover:border-cyan-300"
              }`}
              key={option.value}
            >
              <input
                checked={isSelected}
                className="sr-only"
                name="scoring_preset"
                onChange={() => onChange(option.value)}
                type="radio"
                value={option.value}
              />
              <span className="flex items-center gap-2">
                <span
                  aria-hidden
                  className={`flex h-4 w-4 items-center justify-center rounded-full border ${
                    isSelected ? "border-cyan-600" : "border-slate-300 dark:border-slate-700"
                  }`}
                >
                  {isSelected && <span className="h-2 w-2 rounded-full bg-cyan-700" />}
                </span>
                <span className="text-sm font-bold text-slate-900 dark:text-white">{option.title}</span>
                {option.badge && (
                  <span className="text-[11px] font-semibold text-slate-400 dark:text-slate-500">
                    {option.badge}
                  </span>
                )}
              </span>
              <span className="mt-1.5 block break-keep text-xs leading-5 text-slate-500 dark:text-slate-400">
                {option.description}
              </span>
              <span className="mt-2 block text-[11px] font-semibold leading-4 text-slate-400 dark:text-slate-500">
                {option.weights
                  .map((weight) => `${weight.shortLabel} ${weight.weight}`)
                  .join(" · ")}
              </span>
            </label>
          );
        })}
      </div>

      <div className="mt-3 rounded-2xl border border-slate-200 dark:border-slate-800 bg-slate-50 dark:bg-slate-800/50 p-4">
        <p className="text-xs font-semibold text-slate-400 dark:text-slate-500">
          선택한 프리셋 — {selectedOption.title} 가중치
        </p>
        <div className="mt-2 grid gap-1.5">
          {selectedOption.weights.map((weight) => (
            <div className="flex items-center gap-2" key={weight.label}>
              <span className="w-24 shrink-0 break-keep text-xs text-slate-500 dark:text-slate-400">
                {weight.label}
              </span>
              <div className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-700">
                {weight.weight > 0 && (
                  <div
                    className="h-full rounded-full bg-cyan-500"
                    style={{ width: `${Math.min(weight.weight * 2.5, 100)}%` }}
                  />
                )}
              </div>
              <span className="w-7 shrink-0 text-right text-xs font-bold text-slate-700 dark:text-slate-200">
                {weight.weight}
              </span>
            </div>
          ))}
        </div>
        <p className="mt-2 text-[11px] leading-4 text-slate-400 dark:text-slate-500">
          회귀 안정성은 평소 수준(최근 7회 중앙값)에서 평소 흔들림을 벗어난 하락 폭으로
          계산되며 첫 검사에서는 평가에서 제외됩니다. 가중치 0인 항목은 수집돼도 점수에
          반영되지 않습니다.
        </p>
      </div>

      <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
        변경은 다음 검사부터 적용됩니다. 이미 저장된 점수는 당시 기준 그대로 유지됩니다.
      </p>
    </fieldset>
  );
}

function formFromProject(project: Project): ProjectFormState {
  return {
    name: project.name,
    serviceUrl: project.service_url,
    description: project.description ?? "",
    environment: project.environment,
    scoringPreset: project.scoring_preset ?? "service",
    scanIntervalMinutes: String(project.scan_interval_minutes),
    scheduledScansEnabled: project.scheduled_scans_enabled,
    scheduledScenariosEnabled: project.scheduled_scenarios_enabled,
    responseTimeThresholdMs: String(project.response_time_threshold_ms),
    qualityScoreThreshold: String(project.quality_score_threshold)
  };
}

function buildProjectPayload(
  form: ProjectFormState
): { ok: true; payload: ProjectPayload } | { ok: false; message: string } {
  const name = form.name.trim();
  const serviceUrl = normalizeServiceUrl(form.serviceUrl);
  const description = form.description.trim();

  if (!name) {
    return { ok: false, message: "Project name을 입력하세요." };
  }

  if (!isHttpUrl(serviceUrl)) {
    // 무엇이 거부됐는지 보여준다 — 눈에 보이지 않는 문자가 섞였을 때 특히 필요하다.
    return {
      ok: false,
      message: `서비스 URL을 해석하지 못했습니다: "${serviceUrl}" — https://example.com 형식으로 입력하세요.`
    };
  }

  const scanIntervalMinutes = parseScanIntervalMinutes(form.scanIntervalMinutes);
  if (scanIntervalMinutes === null) {
    return {
      ok: false,
      message: `Scan interval은 ${MIN_SCAN_INTERVAL_MINUTES}분 이상 ${MAX_SCAN_INTERVAL_MINUTES.toLocaleString("ko-KR")}분 이하의 정수여야 합니다.`
    };
  }

  const responseTimeThresholdMs = parseIntegerInRange(form.responseTimeThresholdMs, 1, 600_000);
  if (responseTimeThresholdMs === null) {
    return {
      ok: false,
      message: "Response threshold는 1ms 이상 600,000ms 이하의 정수여야 합니다."
    };
  }

  const qualityScoreThreshold = parseIntegerInRange(form.qualityScoreThreshold, 0, 100);
  if (qualityScoreThreshold === null) {
    return { ok: false, message: "Quality threshold는 0 이상 100 이하의 정수여야 합니다." };
  }

  return {
    ok: true,
    payload: {
      name,
      service_url: serviceUrl,
      description: description || null,
      environment: form.environment,
      scoring_preset: form.scoringPreset,
      scan_interval_minutes: scanIntervalMinutes,
      scheduled_scans_enabled: form.scheduledScansEnabled,
      // 정기 검사가 꺼져 있으면 시나리오 포함도 끈 값으로 저장한다 — 정기 검사 없이는
      // 뜻이 없는 설정이 켜진 채로 남지 않게.
      scheduled_scenarios_enabled: form.scheduledScansEnabled && form.scheduledScenariosEnabled,
      response_time_threshold_ms: responseTimeThresholdMs,
      quality_score_threshold: qualityScoreThreshold
    }
  };
}

function parseIntegerInRange(value: string, min: number, max: number): number | null {
  const parsed = Number(value);

  if (!Number.isInteger(parsed) || parsed < min || parsed > max) {
    return null;
  }

  return parsed;
}

const VERIFICATION_RESET_MESSAGE =
  "프로젝트 설정을 저장했습니다. 서비스 URL의 호스트가 바뀌어 도메인 인증이 초기화되었습니다. 새 주소에 meta 태그가 배포되어 있는지 확인한 뒤 'Meta 태그 확인'으로 다시 인증하세요. 그때까지 검사는 실행되지 않습니다.";

const projectMutationMessage: Record<
  Exclude<SubmitState, "idle" | "submitting" | "success" | "verification-reset">,
  string
> = {
  invalid:
    "프로젝트 정보를 저장하지 못했습니다. URL이 허용되지 않았거나 입력값이 범위를 벗어났습니다.",
  "limit-reached": `한 계정에 프로젝트는 ${MAX_PROJECTS_PER_ACCOUNT}개까지 만들 수 있습니다. 쓰지 않는 프로젝트를 삭제한 뒤 다시 시도하세요.`,
  unauthorized: "로그인 세션이 만료되었습니다. 다시 로그인하세요.",
  "not-found": "프로젝트를 찾을 수 없습니다. 대시보드에서 다시 선택하세요.",
  unavailable: "저장에 실패했습니다. 잠시 후 다시 시도하세요."
};

const verificationActionMessage: Record<
  Exclude<VerifyActionState, "idle" | "verifying" | "success" | "verification-failed">,
  string
> = {
  unauthorized: "로그인 세션이 만료되었습니다. 다시 로그인하세요.",
  "not-found": "프로젝트를 찾을 수 없습니다. 대시보드에서 다시 선택하세요.",
  unavailable: "인증 요청에 실패했습니다. 잠시 후 다시 시도하세요."
};
