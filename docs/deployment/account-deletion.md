# 계정 삭제 요청 처리

[개인정보 안내](../../apps/web/app/privacy/page.tsx)(`/privacy`)는 "가입한 이메일 주소로 요청하면 계정과
그 계정의 프로젝트를 모두 지운다"고 약속한다. 화면에서 스스로 지우는 기능은 아직 없으므로 운영자가
아래 순서로 처리한다. 배경은 [결정 0007](../decisions/0007-per-account-usage-limits.md)에 있다.

프로젝트나 시나리오 하나만 지우려는 요청은 이 절차가 아니다. 사용자가 화면에서 직접 지울 수 있다.

## 무엇이 지워지고 무엇이 남나

| 대상 | 어떻게 되나 |
|---|---|
| 계정, 프로젝트, 시나리오, 검사·시나리오 실행 기록, 점수, AI 진단, 장애, 알림, 조사, 배포 토큰, 인증·재설정 링크 | 사용자 행을 지우는 순간 외래 키를 따라 함께 지워진다 |
| 검사 결과 파일(측정 원본, 화면 캡처) | 정리 작업이 다음에 돌 때 지운다(4단계). 6시간 간격으로 돌고, 마지막으로 바뀐 지 1시간이 지난 폴더를 한 번에 500개까지 지운다 |
| 서버 안의 백업 | 데이터베이스 사본 14일, 결과 파일 묶음 28일 뒤 사라진다 |
| 서버 밖의 백업 | 자동 삭제 규칙이 없어 직접 지우기 전까지 남는다 ([복구 런북](restore-runbook.md)의 백업 구조) |
| 서버 디스크 백업 | 주 1회, 4개까지 두므로 4주쯤 뒤 사라진다 |
| 서버 로그 | 구성 요소마다 100MB가 차면 오래된 것부터 사라진다 |
| 보내는 메일 계정의 보낸편지함 | 가입한 주소와 프로젝트의 알림 주소로 보낸 인증·재설정·알림 메일의 사본이 남는다. 직접 지운다(5단계) |
| 운영자 알림 채널 | 오류 알림에 그 계정의 프로젝트 id나 그때 처리하던 값이 섞여 있을 수 있다. 찾아 지운다(5단계) |
| 이미 밖으로 나간 것 | 받는 사람에게 간 메일, webhook으로 보낸 알림, AI 모델 제공처로 보낸 요청은 여기서 지울 수 없다 |

"사용자 행을 지우면 모든 표에서 그 계정의 행이 사라진다"는 것은 테스트가 실제 스키마에서 확인한다
(`apps/api/tests/test_account_deletion.py`). 표를 새로 만들면 그 테스트가 실패해 이 문서를 다시 보게
한다.

## 순서

### 1. 요청한 사람이 계정 주인인지 확인한다

메일의 보낸 사람 주소는 꾸밀 수 있다. **가입한 주소로 확인 메일을 보내고, 그 주소에서 답이 온 뒤에
지운다.** 다른 주소에서 온 요청에는 가입한 주소로 다시 보내 달라고 답한다. 삭제는 되돌릴 수 없으므로
이 단계를 건너뛰지 않는다.

### 2. 지워질 것을 본다

서버에서 실행한다. 이메일 주소는 요청 메일의 것으로 바꾼다.

```bash
cd ~/AIM
source <(grep -E '^POSTGRES_(USER|DB)=' .env.production)
docker compose --env-file .env.production -f infra/compose.yaml exec -T postgres \
  psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v email='user@example.com' <<'SQL'
select u.id, u.created_at,
  (select count(*) from projects p where p.owner_id = u.id) as projects,
  (select count(*) from check_runs c where c.requested_by_id = u.id) as check_runs,
  (select count(*) from scenario_runs s where s.requested_by_id = u.id) as scenario_runs,
  (select count(*) from check_runs c where c.requested_by_id = u.id
     and c.status in ('QUEUED', 'RUNNING', 'ANALYZING')) as active_check_runs,
  (select count(*) from scenario_runs s where s.requested_by_id = u.id
     and s.status in ('QUEUED', 'RUNNING')) as active_scenario_runs
from users u
where lower(u.email) = lower(:'email');

select p.id as project_id, p.service_url, p.alert_recipient_email
from projects p
join users u on u.id = p.owner_id
where lower(u.email) = lower(:'email');
SQL
```

- 첫 표에 한 줄이 나와야 한다. 나오지 않으면 그 주소로 가입한 계정이 없는 것이다.
- `active_*`가 0이 아니면 검사가 도는 중이다. 끝난 뒤(몇 분) 다시 확인하고 진행한다. 도는 중에 지우면
  워커가 이미 없는 기록을 상대로 남은 작업을 하게 된다.
- `id`를 다음 단계에 쓴다. 3단계는 id와 이메일이 둘 다 맞는 행만 지우므로, 다른 계정의 id를 잘못
  붙여 넣어도 지워지지 않는다.
- 둘째 표는 5단계에서 쓴다. 프로젝트 id와 서비스 주소로 운영자 알림 채널을 찾고, 알림 수신 주소로
  보낸편지함을 찾는다. 지운 뒤에는 조회할 수 없으니 5단계가 끝날 때까지만 메모해 두고, 끝나면
  버린다.

### 3. 지운다

2단계에서 `active_*`가 0인 것을 본 뒤 바로 이어서 실행한다. 그 사이에 정기 검사가 시작될 수 있다.
겹치면 워커가 이미 없는 기록을 상대로 남은 작업을 하게 되고, 그때 쓰인 파일은 기록이 없으므로 정리
작업이 지운다.

```bash
docker compose --env-file .env.production -f infra/compose.yaml exec -T postgres \
  psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 \
  -v user_id='<2단계의 id>' -v email='user@example.com' <<'SQL'
begin;
delete from users where id = :'user_id' and lower(email) = lower(:'email');
select
  (select count(*) from users where id = :'user_id') as users,
  (select count(*) from projects where owner_id = :'user_id') as projects,
  (select count(*) from check_runs where requested_by_id = :'user_id') as check_runs,
  (select count(*) from scenario_runs where requested_by_id = :'user_id') as scenario_runs;
commit;
SQL
```

`DELETE 1`이 찍히고 네 값이 모두 0이어야 한다. `DELETE 0`이면 아무것도 지워지지 않은 것이다 — id와
이메일이 같은 계정의 것이 아니다. 2단계부터 다시 본다.

로그인해 있던 브라우저는 다음 요청에서 로그아웃된다.

### 4. 결과 파일이 지워졌는지 확인한다

정리 작업이 다음에 돌 때 그 계정의 실행 폴더를 지운다. 그때가 언제인지는 정해져 있지 않다. 정리는
6시간 간격으로 돌지만 배포로 스케줄러(`beat`)가 새로 만들어지면 그 간격을 처음부터 다시 세고, 마지막
파일이 쓰인 지 1시간이 안 된 폴더는 그다음 실행으로 넘어가며, 한 번에 500개까지만 지운다.

다음 날 워커 로그를 본다.

```bash
docker compose --env-file .env.production -f infra/compose.yaml logs --since 24h worker \
  | grep -i 'orphaned run director' | tail -5
```

- `Removed orphaned run directories.` 줄의 `deleted_orphan_directory_count`가 지운 개수다.
- 같은 줄의 `failed_orphan_directory_count`나 `unchecked_orphan_directory_count`가 0이 아니면 남은
  폴더가 있다. 이때 정리 작업은 실패로 끝나고 운영자 알림이 온다(`Orphaned run directories need
  attention`). 사유는 둘 중 하나다.
  - 지울 수 없는 폴더가 있다(권한 등). `Failed to remove an orphaned run directory.` 줄에 실행 id가
    있다.
  - 그 종류의 실행 기록이 하나도 남지 않았다(`... because the run table is empty.`). 지운 계정이
    검사나 시나리오 실행을 가진 마지막 계정이었다는 뜻이다. 정리 작업은 빈 표 앞에서는 지우지
    않는다 — 빈 데이터베이스에 결과 파일 볼륨이 잘못 붙은 경우와 구별할 수 없어서다. 그 종류의
    실행이 다시 하나라도 기록되면(운영자 프로젝트에서 검사나 시나리오를 한 번 실행) 다음 정리 때
    남은 폴더가 지워진다.

### 5. 운영자 쪽에 남은 사본을 지운다

- **보내는 메일 계정의 보낸편지함.** 가입한 주소로 보낸 메일(가입 인증, 비밀번호 재설정)과, 2단계에서
  본 알림 수신 주소로 보낸 장애 알림 메일을 받는 사람 주소로 찾아 지운다. 휴지통에서도 지운다.
- **운영자 알림 채널.** 요청한 이메일 주소, 2단계에서 본 프로젝트 id와 서비스 주소로 검색해, 그 계정의
  것이 들어간 알림이 있으면 지운다. 오류 알림에는 요청 경로(프로젝트 id가 들어간다)와 오류 내용이
  들어가고, 오류 내용에는 그때 처리하던 값이 섞일 수 있다.

### 6. 적어 둔다

지운 날짜와 2단계의 `id`만 적어 둔다(이메일 주소는 적지 않는다). **그 날짜보다 앞선 백업으로
데이터베이스를 복원하면 지운 계정이 되살아난다.** 복원한 뒤에는 적어 둔 id로 계정이 되살아났는지
보고(`select id, email from users where id = '<적어 둔 id>';`), 되살아났으면 그 행의 이메일을 넣어
3단계와 4단계를 다시 실행한다.

### 7. 답한다

지운 날짜와 함께, 백업에 사본이 남는 기간을 알린다(위 표). 서버 밖의 백업에서도 지워 달라는 요청이면
해당 기간의 데이터베이스 사본을 저장소에서 직접 지워야 한다. 그 사본으로는 더 복구할 수 없게 되므로,
지우기 전에 그보다 새로운 사본이 있는지 확인한다.
