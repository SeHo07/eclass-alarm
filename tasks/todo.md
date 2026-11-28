# eclass-alarm TODO

- [x] 이클래스 구조 분석 (docs/STRUCTURE.md)
- [x] 수집기: 강좌/동영상/과제·퀴즈 마감 + 완료 여부
- [x] 텔레그램 알림: 3시간/1시간 전, [확인] 누를 때까지 1분 간격 반복
- [x] 명령어 /list /week, '확인' 텍스트로 전체 정지
- [x] 주간 요약 (월 07:53 KST)
- [x] GitHub Actions (10분 cron, 상태는 actions cache, keepalive)
- [x] 오프라인 단위 테스트 (pytest)
- [ ] Secrets 등록 후 Actions에서 test 모드 실행 → 실제 로그인/발송 검증
- [x] 로그인 최소화: 미완료 마감 3시간 이내일 때만 10분 간격, 평소엔 3시간마다 + 매번 로그아웃
- [x] /hw /att 명령
- [x] 게시판(공지·자료실) 과제 감지 + 질의응답 제출 확인 (확인 버튼)
- [x] ~~cron-job.org~~ → keeper로 대체
- [x] 보안문자 대응: 이미지를 텔레그램으로 보내고 사람이 답장 → 로그인, 세션 암호화 저장 + 10분마다 연장
- [x] 날짜 형식 확대(2026.11.30, 11.30(월), 자정, 오후 6시 등) + 사진 공지 OCR(tesseract kor)
- [x] /boards 판독 로그, /add /del /tasks 직접 관리, 날짜 못 읽은 과제 공지는 따로 알림
- [x] keeper: main 갱신 감지 시 자동 재시작
- [x] 오라클 서버(Osaka, E2.1.Micro)로 이전, GitHub keeper 중지
- [ ] 실제 알림 1회 관찰 후 간격 조정

## 리뷰
- 해외(GitHub 러너) IP에서 이클래스 접속이 막히면 → 국내 VM 또는 대안 필요
