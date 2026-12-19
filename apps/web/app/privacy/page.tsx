import type { Metadata } from "next";
import type { ReactNode } from "react";
import { CONTACT_EMAIL } from "@/lib/contact";
import {
  EMAIL_VERIFICATION_LINK_HOURS,
  INCIDENT_RESULT_FILE_RETENTION_DAYS,
  LOCAL_DATABASE_BACKUP_RETENTION_DAYS,
  LOCAL_RESULT_FILE_BACKUP_RETENTION_DAYS,
  LOG_CAP_MEGABYTES_PER_SERVICE,
  MAX_SCREENSHOTS_SENT_FOR_INVESTIGATION,
  PASSWORD_RESET_LINK_MINUTES,
  REQUEST_COUNT_WINDOW_SECONDS,
  RESULT_FILE_RETENTION_DAYS,
  SESSION_IDLE_MINUTES
} from "@/lib/privacyFacts";

// 개인정보 안내. 로그인하지 않아도 열리는 정적 페이지다.
//
// 이 글의 문장은 서비스가 실제로 하는 일을 옮겨 적은 것이다. 동작을 바꾸면 이 글도
// 함께 고친다. 숫자는 lib/privacyFacts.ts에서 오고 테스트가 서버 설정과 비교한다.
// 숫자가 아닌 문장이 어디서 왔는지:
//   저장하는 것        apps/api/src/aim_api/models/
//   밖으로 보내는 곳   services/ai_report_narratives.py(진단 입력은 schemas/ai_diagnosis.py),
//                      aim_worker/agent/render.py, services/alert_delivery.py,
//                      services/ops_alerts.py와 그것을 부르는 main.py·aim_worker/celery_app.py
//   보관 기간          services/artifact_retention.py, scripts/backup-*.sh,
//                      docs/deployment/restore-runbook.md
//   서버 로그          infra/compose.yaml의 로그 설정, infra/caddy/Caddyfile(접속 기록을 켜지
//                      않았다. 처리하지 못한 요청만 프록시가 접속 주소와 함께 남긴다)
//   쿠키               auth_cookies.py, components/AppHeader.tsx
//   지우는 방법        모델의 외래 키(ondelete), aim_worker/tasks.py의 정리 작업,
//                      docs/deployment/account-deletion.md
//
// 코드가 아니라 운영 설정에 달린 문장도 있다. 아래를 바꾸면 이 글을 함께 고친다.
//   서버가 있는 곳과 백업 저장소 (Oracle Cloud 도쿄)
//   메일을 보내는 곳 (SMTP_HOST). 보낸 메일의 사본이 보내는 계정의 보낸편지함에 남는다는
//     문장은 Gmail의 동작에 달려 있다
//   AI 모델을 제공하는 곳 (ANTHROPIC_API_KEY)
//   운영자 알림이 가는 곳 (OPS_WEBHOOK_URL)
//   서버 밖 백업의 자동 삭제 규칙, 서버 디스크 백업의 주기와 개수
//   프록시의 접속 기록 (Caddyfile에 log를 넣으면 모든 요청의 접속 주소가 남는다)

export const metadata: Metadata = {
  title: "개인정보 안내 | AIM",
  description: "AIM이 무엇을 저장하고, 어디로 보내고, 언제 지우는지 적은 글입니다."
};

// 마지막으로 고친 날. 글의 내용을 바꾸면 함께 바꾼다.
const LAST_UPDATED = "2026년 12월 19일";

export default function PrivacyPage() {
  return (
    <main className="mx-auto w-full max-w-3xl px-6 pb-24 pt-12 text-[15px] leading-7 text-slate-700 dark:text-slate-300">
      <h1 className="text-3xl font-black tracking-tight text-slate-900 sm:text-4xl dark:text-white">
        개인정보 안내
      </h1>
      <p className="mt-4 break-keep text-base leading-8 text-slate-600 dark:text-slate-300">
        AIM이 무엇을 저장하고, 어디로 보내고, 언제 지우는지 적었습니다. 서비스가 실제로 하는
        일을 그대로 옮긴 글이고, 동작이 바뀌면 이 글도 함께 고칩니다.
      </p>
      <p className="mt-2 text-sm text-slate-500 dark:text-slate-400">
        마지막으로 고친 날 {LAST_UPDATED}
      </p>

      <ul className="mt-8 space-y-2 break-keep border-l-2 border-cyan-600 pl-5 text-slate-800 dark:border-cyan-400 dark:text-slate-200">
        <li>저장하는 것은 가입한 이메일, 등록한 서비스 주소와 설정, 그 서비스를 검사한 결과입니다.</li>
        <li>
          데이터는 일본 도쿄의 서버에 두고, 메일 발송과 AI 진단처럼 필요한 일에만 밖으로
          보냅니다. 보내는 곳은 아래에 모두 적었습니다.
        </li>
        <li>광고나 방문 분석 도구는 쓰지 않습니다.</li>
        <li>프로젝트는 설정 화면에서 바로 지울 수 있고, 계정은 아래 주소로 요청하면 지웁니다.</li>
      </ul>

      <Section title="저장하는 것">
        <Group title="계정">
          <li>이메일 주소</li>
          <li>비밀번호. 적은 글자 그대로가 아니라 되돌릴 수 없게 바꾼 값만 저장합니다.</li>
          <li>가입한 시각, 이메일을 확인한 시각 같은 계정 상태 값</li>
          <li>
            가입 인증 링크와 비밀번호 재설정 링크의 기록. 링크 그대로가 아니라 되돌릴 수 없게
            바꾼 값과 만료 시각, 쓴 시각을 저장합니다.
          </li>
        </Group>
        <Group title="프로젝트">
          <li>이름, 서비스 주소, 설명, 환경</li>
          <li>검사 주기, 응답 시간과 품질 점수의 기준값, 채점 방식</li>
          <li>알림을 받을 이메일 주소와 webhook 주소 (설정한 경우)</li>
          <li>
            도메인 소유 확인에 쓰는 값과 배포 연동 토큰. 토큰은 되돌릴 수 없게 바꾼 값만
            저장합니다.
          </li>
        </Group>
        <Group title="시나리오">
          <li>이름과 설명, 단계마다 적은 동작·대상·값</li>
        </Group>
        <p className="mt-3 break-keep rounded-2xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm leading-6 text-amber-900 dark:border-amber-800 dark:bg-amber-950/50 dark:text-amber-200">
          시나리오 단계에 적은 값은 적은 그대로 저장되고, 단계가 실패하면 오류 내용이나 화면
          캡처에 드러날 수 있습니다. 실제로 쓰는 계정의 비밀번호는 넣지 말고, 검사에만 쓰는
          계정을 따로 만들어 쓰세요.
        </p>
        <Group title="검사 결과">
          <li>응답 코드와 응답 시간, 리다이렉트 횟수, 인증서 정보</li>
          <li>배포 검사를 요청할 때 함께 보낸 배포 식별자 (커밋 해시 같은 값)</li>
          <li>Lighthouse 점수와 지표, 측정 원본 파일</li>
          <li>
            시나리오 단계별 결과와 오류 내용, 브라우저 콘솔 오류, 실패한 요청의 주소, 실패한
            단계의 화면 캡처, 페이지 안의 링크 일부
          </li>
          <li>점수와 등급, 이전 검사와 비교한 값, AI 진단 글</li>
          <li>장애 기록, 보낸 알림의 받는 주소·제목·본문, 장애 조사 결과와 거기에 남긴 평가</li>
        </Group>
        <Group title="서버 로그와 접속 주소">
          <li>
            서버 로그에는 요청 시각과 경로, 응답 코드, 그리고 오류가 났을 때의 내용이 남습니다.
            검사하다 난 오류에는 검사하던 서비스 주소가 함께 남습니다.
          </li>
          <li>
            접속 IP 주소는 로그인과 가입 같은 요청의 횟수를 {REQUEST_COUNT_WINDOW_SECONDS / 60}분
            단위로 세는 데 쓰고, 계정이나 프로젝트 기록에는 저장하지 않습니다.
          </li>
          <li>
            서버가 요청을 처리하지 못했을 때(배포로 잠깐 끊긴 동안 등)는 그 요청의 접속 IP 주소와
            경로, 브라우저 종류가 서버 로그에 남습니다.
          </li>
        </Group>
      </Section>

      <Section title="어디에 쓰는지">
        <ul className="mt-3 list-disc space-y-1 break-keep pl-5">
          <li>로그인하고 본인을 확인하는 데 (가입 인증 메일, 비밀번호 재설정)</li>
          <li>등록한 서비스를 검사하고 결과와 변화를 보여 주는 데</li>
          <li>켜 둔 알림을 보내는 데</li>
          <li>서비스의 오류를 찾아 고치는 데</li>
        </ul>
      </Section>

      <Section title="밖으로 보내는 곳">
        <Rows>
          <Row term="Oracle Cloud (일본 도쿄)">
            AIM 전체가 이곳의 서버 한 대에서 돌아갑니다. 위에 적은 것이 모두 여기에 저장되고,
            백업도 같은 클라우드의 저장소에 둡니다.
          </Row>
          <Row term="Google (Gmail)">
            메일을 보낼 때 받는 주소와 메일 내용을 넘깁니다. 가입 인증 메일, 비밀번호 재설정
            메일, 그리고 프로젝트에서 켠 경우 장애 알림 메일(프로젝트 이름, 장애 제목과
            요약)입니다. 보낸 메일의 사본은 보내는 메일 계정의 보낸편지함에 남습니다.
          </Row>
          <Row term="Anthropic (AI 모델)">
            AI 진단 글을 쓸 때 서비스 주소와 검사 결과를 보냅니다. 점수와 지적 항목, 시나리오
            단계의 동작·대상·오류 내용, 콘솔 오류, 실패한 요청의 주소, 배포 식별자가 들어가고,
            검사·프로젝트·계정을 가리키는 내부 식별 번호(이름이나 이메일이 아닌 무작위 값)도 함께
            들어갑니다. 직접 시작한 검사와 배포 검사에서 보내고, 정기 검사에서는 문제가 보일 때만
            보냅니다. 장애가 열리거나 결과 화면에서 조사를 요청하면 원인을 조사하면서 그 검사의
            결과에 더해 프로젝트 설정(서비스 주소, 기준값, 시나리오가 여는 주소), 최근 검사들의
            점수와 응답 시간, 페이지 안의 링크 일부, 실패한 단계의 화면 캡처를 최대{" "}
            {MAX_SCREENSHOTS_SENT_FOR_INVESTIGATION}장 보냅니다. 계정의 이메일 주소와 비밀번호는
            보내지 않습니다.
          </Row>
          <Row term="등록한 webhook">
            프로젝트에 Slack, Discord 같은 곳의 webhook 주소를 넣었다면 장애와 복구, 배포 검사
            요약, 장애 조사 결과를 그 주소로 보냅니다. 프로젝트 이름, 점수, 요약, 결과 화면
            링크가 들어갑니다.
          </Row>
          <Row term="운영자의 Discord">
            서버나 검사 작업에서 처리하지 못한 오류가 나면 운영자에게 알림이 갑니다. 요청 경로나
            작업 이름, 오류 내용이 들어가고, 오류 내용에는 그때 처리하던 값이 섞일 수 있습니다.
          </Row>
        </Rows>
      </Section>

      <Section title="얼마나 보관하는지">
        <Rows>
          <Row term="계정, 프로젝트, 시나리오, 검사 기록">
            직접 지우거나 삭제를 요청할 때까지 둡니다.
          </Row>
          <Row term="검사 결과 파일">
            측정 원본 파일은 {RESULT_FILE_RETENTION_DAYS}일 뒤 지웁니다. 실패한 시나리오 실행의 화면
            캡처, 그리고 실행 자체가 실패한 검사·장애가 열리거나 풀린 검사·조사한 검사(조사 중의
            재검사 포함)의 파일은 {INCIDENT_RESULT_FILE_RETENTION_DAYS}일 둡니다. 비교 기준으로 정해
            둔 검사의 파일은 기준에서 내리거나 프로젝트를 지울 때까지 둡니다.
          </Row>
          <Row term="메일로 보낸 링크">
            가입 인증 링크는 {EMAIL_VERIFICATION_LINK_HOURS}시간, 비밀번호 재설정 링크는{" "}
            {PASSWORD_RESET_LINK_MINUTES}분 동안만 쓸 수 있고 한 번 쓰면 끝납니다. 링크의 기록은
            계정을 지울 때까지 둡니다.
          </Row>
          <Row term="보낸 메일의 사본">
            보내는 메일 계정의 보낸편지함에 남습니다. 계정을 지울 때 가입한 주소와 프로젝트의
            알림 주소로 보낸 메일을 함께 지웁니다.
          </Row>
          <Row term="운영자 알림 기록">
            운영자의 Discord 채널에 남습니다. 계정을 지울 때 그 계정의 정보가 들어간 알림을 찾아
            지웁니다.
          </Row>
          <Row term="로그인 상태">쓰지 않으면 길어도 {SESSION_IDLE_MINUTES}분 뒤에 풀립니다.</Row>
          <Row term="서버 로그">
            구성 요소마다 {LOG_CAP_MEGABYTES_PER_SERVICE}MB까지만 두고, 넘치면 오래된 것부터
            지워집니다.
          </Row>
          <Row term="서버 안의 백업">
            데이터베이스 사본은 {LOCAL_DATABASE_BACKUP_RETENTION_DAYS}일, 검사 결과 파일 묶음은{" "}
            {LOCAL_RESULT_FILE_BACKUP_RETENTION_DAYS}일 둡니다.
          </Row>
          <Row term="서버 밖의 백업">
            같은 클라우드의 다른 저장소에 데이터베이스 사본을 매일, 검사 결과 파일 묶음을 매주
            올립니다. 이 사본은 아직 자동으로 지우지 않습니다.
          </Row>
          <Row term="서버 디스크 백업">서버 디스크 전체를 주 1회 백업하고 4개까지 둡니다.</Row>
        </Rows>
      </Section>

      <Section title="쿠키와 브라우저 저장소">
        <Rows>
          <Row term={<Code>aim_access_token</Code>}>
            로그인 상태를 담는 쿠키입니다. 페이지의 스크립트는 읽을 수 없습니다.
          </Row>
          <Row term={<Code>aim_csrf</Code>}>
            다른 사이트가 로그인한 사용자인 척 요청을 보내지 못하게 막는 데 쓰는 쿠키입니다.
          </Row>
          <Row term={<Code>aim-theme</Code>}>
            밝은 화면과 어두운 화면 가운데 고른 쪽을 브라우저 저장소에 기억합니다.
          </Row>
        </Rows>
        <p className="mt-4 break-keep">광고나 방문 분석을 위한 쿠키는 없습니다.</p>
      </Section>

      <Section title="지우는 방법">
        <Rows>
          <Row term="프로젝트">
            프로젝트 설정 화면의 &lsquo;프로젝트 삭제&rsquo;에서 지웁니다. 그 프로젝트의 시나리오,
            검사 기록, 장애와 알림 기록이 바로 지워집니다. 서버에 남은 검사 결과 파일은 정리 작업이
            지우는데, 보통 하루 안에 끝나고 양이 많으면 며칠 걸릴 수 있습니다.
          </Row>
          <Row term="시나리오">
            시나리오 화면에서 지웁니다. 그 시나리오의 실행 기록도 함께 지워집니다.
          </Row>
          <Row term="계정">
            화면에서 직접 지우는 기능은 아직 없습니다. 가입한 이메일 주소로 아래 주소에 요청하면
            계정과 그 계정의 프로젝트를 모두 지웁니다. 이미 밖으로 보낸 메일과 webhook 알림, AI
            모델 제공처로 보낸 요청은 여기서 지울 수 없고, 받은 쪽에 얼마나 남는지는 그쪽에
            달려 있습니다.
          </Row>
          <Row term="백업에 남는 사본">
            지운 뒤에도 백업에는 위에 적은 기간 동안 남아 있습니다. 서버 밖의 백업은 아직
            자동으로 지우지 않으므로 그 사본에는 더 오래 남습니다.
          </Row>
        </Rows>
      </Section>

      <Section title="문의">
        <p className="mt-3 break-keep">
          이 글에 대해 묻거나 계정 삭제를 요청하려면 아래 주소로 메일을 보내 주세요.
        </p>
        <p className="mt-2">
          {CONTACT_EMAIL ? (
            <a
              className="font-semibold text-cyan-700 underline underline-offset-4 hover:text-cyan-600 dark:text-cyan-400"
              href={`mailto:${CONTACT_EMAIL}`}
            >
              {CONTACT_EMAIL}
            </a>
          ) : (
            // 주소가 정해지기 전의 표시. lib/contact.test.ts가 이 상태로는 병합되지 않게 막는다.
            <span className="font-semibold text-slate-900 dark:text-white">
              주소를 준비하고 있습니다.
            </span>
          )}
        </p>
      </Section>
    </main>
  );
}

function Section({ children, title }: { children: ReactNode; title: string }) {
  return (
    <section className="mt-12 border-t border-slate-300 pt-8 dark:border-slate-800">
      <h2 className="text-xl font-bold tracking-tight text-slate-900 dark:text-white">{title}</h2>
      {children}
    </section>
  );
}

function Group({ children, title }: { children: ReactNode; title: string }) {
  return (
    <>
      <h3 className="mt-6 text-sm font-bold text-slate-900 dark:text-white">{title}</h3>
      <ul className="mt-2 list-disc space-y-1 break-keep pl-5">{children}</ul>
    </>
  );
}

/** 이름과 설명이 짝을 이루는 목록. 좁은 화면에서는 위아래로, 넓은 화면에서는 두 열로 놓인다. */
function Rows({ children }: { children: ReactNode }) {
  return (
    <dl className="mt-4 divide-y divide-slate-200 border-y border-slate-200 dark:divide-slate-800 dark:border-slate-800">
      {children}
    </dl>
  );
}

function Row({ children, term }: { children: ReactNode; term: ReactNode }) {
  return (
    <div className="grid gap-x-8 gap-y-1 py-4 md:grid-cols-[13rem_1fr]">
      <dt className="font-semibold text-slate-900 dark:text-white">{term}</dt>
      <dd className="break-keep">{children}</dd>
    </div>
  );
}

function Code({ children }: { children: ReactNode }) {
  return (
    <code className="rounded-md bg-slate-200 px-1.5 py-0.5 font-mono text-[13px] text-slate-900 dark:bg-slate-800 dark:text-slate-100">
      {children}
    </code>
  );
}
