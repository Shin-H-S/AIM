# 계정 삭제 요청 처리

[개인정보 안내](../../apps/web/app/privacy/page.tsx)(`/privacy`)는 "가입한 이메일 주소로 요청하면 계정과
그 계정의 프로젝트를 모두 지운다"고 약속한다. 화면에서 스스로 지우는 기능은 아직 없으므로 운영자가
아래 순서로 처리한다. 배경은 [결정 0007](../decisions/0007-per-account-usage-limits.md)에 있다.

프로젝트나 시나리오 하나만 지우려는 요청은 이 절차가 아니다. 사용자가 화면에서 직접 지울 수 있다.

## 무엇이 지워지고 무엇이 남나

| 대상 | 어떻게 되나 |
|---|---|
| 계정, 프로젝트, 시나리오, 검사·시나리오 실행 기록, 점수, AI 진단, 장애, 알림, 조사, 배포 토큰, 인증·재설정 링크 | 사용자 행을 지우는 순간 외래 키를 따라 함께 지워진다 |
| 검사 결과 파일(측정 원본, 화면 캡처) | 다음 정리 작업이 지운다. 6시간마다 돌고, 마지막으로 바뀐 지 1시간이 지난 폴더를 한 번에 500개까지 지운다 |
| 서버 안의 백업 | 데이터베이스 사본 14일, 결과 파일 묶음 28일 뒤 사라진다 |
| 서버 밖의 백업 | 자동 삭제 규칙이 없어 직접 지우기 전까지 남는다 ([복구 런북](restore-runbook.md)의 백업 구조) |
| 서버 디스크 백업 | 주 1회, 4개까지 두므로 4주쯤 뒤 사라진다 |
| 서버 로그 | 구성 요소마다 100MB가 차면 오래된 것부터 사라진다 |
| 이미 밖으로 나간 것 | 보낸 메일, webhook으로 보낸 알림, AI 모델 제공처로 보낸 요청은 받은 쪽에 남고 여기서 지울 수 없다 |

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
SQL
```

- 한 줄이 나와야 한다. 나오지 않으면 그 주소로 가입한 계정이 없는 것이다.
- `active_*`가 0이 아니면 검사가 도는 중이다. 끝난 뒤(몇 분) 다시 확인하고 진행한다. 도는 중에 지우면
  워커가 이미 없는 기록을 상대로 남은 작업을 하게 된다.
- `id`를 다음 단계에 쓴다. 이메일이 아니라 id로 지워야 정확히 한 계정만 지워진다.

### 3. 지운다

```bash
docker compose --env-file .env.production -f infra/compose.yaml exec -T postgres \
  psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -v user_id='<2단계의 id>' <<'SQL'
begin;
delete from users where id = :'user_id';
select
  (select count(*) from users where id = :'user_id') as users,
  (select count(*) from projects where owner_id = :'user_id') as projects,
  (select count(*) from check_runs where requested_by_id = :'user_id') as check_runs,
  (select count(*) from scenario_runs where requested_by_id = :'user_id') as scenario_runs;
commit;
SQL
```

`DELETE 1`이 찍히고 네 값이 모두 0이어야 한다. `DELETE 0`이면 id를 잘못 넣은 것이다.

로그인해 있던 브라우저는 다음 요청에서 로그아웃된다.

### 4. 결과 파일은 기다린다

따로 할 일은 없다. 정리 작업이 다음 실행(늦어도 6시간 뒤)에 그 계정의 실행 폴더를 지운다. 폴더가
500개를 넘으면 여러 번에 걸쳐 지워진다. 워커 로그의 `Removed orphaned run directories.` 줄에 지운
개수(`deleted_orphan_directory_count`)가 남는다.

### 5. 적어 둔다

지운 날짜와 2단계의 `id`만 적어 둔다(이메일 주소는 적지 않는다). **그 날짜보다 앞선 백업으로
데이터베이스를 복원하면 지운 계정이 되살아난다.** 복원한 뒤에는 적어 둔 id로 3단계를 다시 실행한다.

### 6. 답한다

지운 날짜와 함께, 백업에 사본이 남는 기간을 알린다(위 표). 서버 밖의 백업에서도 지워 달라는 요청이면
해당 기간의 데이터베이스 사본을 저장소에서 직접 지워야 한다. 그 사본으로는 더 복구할 수 없게 되므로,
지우기 전에 그보다 새로운 사본이 있는지 확인한다.
