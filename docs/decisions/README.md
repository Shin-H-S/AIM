# Architecture Decisions

의미 있는 기술·아키텍처 결정을 기록합니다.

각 기록은 배경, 결정, 검토한 대안과 결과를 포함하며 단순 구현 세부사항은 별도 결정 문서로 만들지 않습니다.

## 기록

- [0001. 알림 채널: 이메일 유지 + Slack/Discord webhook 추가](0001-alert-channels-email-and-webhook.md) (2026-07-08)
- [0002. 조사 에이전트 자동 운영 승격 — 게이트 판정](0002-agent-auto-investigation-gate.md) (2026-07-27)
- [0003. 노이즈를 아는 회귀 판정 — "직전보다 낮다"가 아니라 "평소를 벗어났다"](0003-noise-aware-regression-judgment.md) (2026-12-04)
- [0004. 브라우저의 목적지는 URL이 아니라 연결하는 순간에 검사한다](0004-browser-egress-address-check.md) (2026-12-15)
- [0005. 재측정으로 회귀 확정 — 낮게 나온 성능 점수는 다시 재 본 뒤에 회귀라고 한다](0005-confirm-regression-by-remeasuring.md) (2026-12-18)
- [0006. 정기 검사의 시나리오 — 프로젝트가 켜면 함께 돌리고, 복구는 확인한 검사만 선언한다](0006-scenarios-in-scheduled-checks.md) (2026-12-19)
- [0007. 계정마다 쓸 수 있는 양에 상한을 두고, 무엇을 저장하고 어떻게 지우는지 알린다](0007-per-account-usage-limits.md) (2026-12-19)
