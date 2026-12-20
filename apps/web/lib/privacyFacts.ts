// 개인정보 안내(app/privacy/page.tsx)에 적는 숫자.
//
// 서버 설정을 옮겨 적은 값이다. 설정이 바뀌었는데 안내가 그대로면 공개된 글이 거짓이
// 되므로, privacyFacts.test.ts가 값마다 원래 자리(설정 파일·스크립트)와 비교한다.

/**
 * 검사 결과 파일을 두는 날수. 실패한 시나리오 실행의 파일(화면 캡처)과 실패·장애·조사가
 * 걸린 검사의 파일은 더 오래 둔다.
 */
export const RESULT_FILE_RETENTION_DAYS = 14;
export const INCIDENT_RESULT_FILE_RETENTION_DAYS = 90;

/** 쓰지 않는 로그인이 풀리기까지의 가장 긴 시간(분). */
export const SESSION_IDLE_MINUTES = 30;

/** 메일로 보낸 링크를 쓸 수 있는 시간. */
export const PASSWORD_RESET_LINK_MINUTES = 30;
export const EMAIL_VERIFICATION_LINK_HOURS = 24;

/** 구성 요소 하나가 로그를 두는 용량(MB). 넘치면 오래된 것부터 지워진다. */
export const LOG_CAP_MEGABYTES_PER_SERVICE = 100;

/** 서버 안의 백업을 두는 날수. */
export const LOCAL_DATABASE_BACKUP_RETENTION_DAYS = 14;
export const LOCAL_RESULT_FILE_BACKUP_RETENTION_DAYS = 28;

/** 장애를 조사할 때 AI 모델에 함께 보내는 실패 화면 캡처의 최대 수. */
export const MAX_SCREENSHOTS_SENT_FOR_INVESTIGATION = 2;

/**
 * 로그인·가입 요청의 횟수를 세는 단위(초). 서비스가 접속 IP 주소를 쓰는 곳은 이 계산뿐이다
 * (처리하지 못한 요청은 프록시가 접속 주소와 함께 로그에 남긴다 — 안내 페이지에 적었다).
 */
export const REQUEST_COUNT_WINDOW_SECONDS = 60;
