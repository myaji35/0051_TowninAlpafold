# 에이픽(apick) 등기부 API 기술 분석 (ISS-436)

> 2026-11-26 대표님 결정: **API 문서 검토로 기술 분석만 하고, 등기부는 현재대로 PDF 첨부 방식으로 마무리한다.** 연동 코드는 만들지 않았다.
> 근거 문서: https://apick.app/dev_guide/registry_realestate_search , https://apick.app/dev_guide/registry_realestate_jobs , https://apick.app/dev_guide/test_api (2026-11-26 확인. 옛 주소 /dev_guide/iros1·iros2 는 410).

## 1. 결론
- 기술적으로 붙일 수 있다. 우리 생성기는 이미 등기부 PDF 를 읽으므로(`--registry`), 연동은 "주소 → 에이픽 → PDF 저장 → --registry" 경로 하나만 추가하면 된다. 예상 작업량은 1~2일(테스트 포함).
- 비용은 1통 약 1,340원(검색 40P + 열람 1,300P, 1P=1원), 포인트는 최소 55,000원부터 미리 충전한다.
- 지금은 첨부 방식으로 충분하다. 자동 열람은 물건 수가 늘어 손으로 받기 번거로워질 때 다시 검토한다.

## 2. API 구조
| 단계 | 호출 | 핵심 | 요금 |
|---|---|---|---|
| 검색 | POST /rest/registry_realestate_search (query=주소 또는 고유번호 14자리, queries=JSON 배열 최대 50건) | data.targets[]: index, pin, kind(토지/건물/집합건물), address, lot_address, status | 40P/검색어. 결과 없어도 정상 종료면 차감 |
| 접수 | POST /rest/registry_realestate_jobs (pin 또는 query+index, usage=view/issue, record_scope, include_cancelled, publish_resident_no=false, idempotency_key) | data.job_id, status=waiting | view 1,300P / issue 1,700P, 접수 즉시 차감 |
| 결과 | POST /rest/registry_jobs/{job_id}/download (format 생략=pdf, json=구조화) | 완료 시 본문이 application/pdf 바이너리, 미완료 시 JSON waiting. 3~5초 간격 폴링, 처리 한도 180초 | 첫 조회 0P, 이후 30P/회. PDF 보관 90일 |

- 공통: 헤더 `Authorization: Bearer <키>`, multipart/form-data. HTTP 200 이어도 `result.error`·`data.error_code` 가 있으면 실패.
- 테스트: 주소 끝에 `/test` 를 붙이면 고정 응답·무과금(공식 안내). 등기 API 에서 동작하는지는 미확인.
- `format=json` 이면 `data.structured`(표제부·갑구·을구·요약)를 준다 — 우리 PDF 파서를 거치지 않고 바로 쓸 수 있는 선택지.

## 3. 연동 시 설계 포인트 (구현할 때 그대로 쓰면 된다)
1. **과금 방어**: 유료이므로 기본 꺼짐, 명시 플래그(`--fetch-registry`·화면 체크박스)일 때만 호출. 같은 pin 의 PDF 가 90일 안에 이미 있으면 재사용. `idempotency_key=<pin>-<날짜>` 로 재시도 중복 과금 차단. 결과 PDF 는 한 번만 내려받아 저장(재조회 30P).
2. **대상 선택**: 검색 결과 중 입력 지번과 `lot_address` 가 일치하는 것만 산다. 불일치·여러 건이면 사지 않고 멈춘다(엉뚱한 등기부 구매 방지). 토지·건물 등기부가 따로라 둘 다 사면 2통(약 2,680원).
3. **실패·환급**: status=failed 면 같은 job_id 로 결과 조회를 한 번 불러야 환급된다(24시간 내). 대상 없음·발급 불가(REGISTRY_NOT_ISSUABLE)·빈 문서(REGISTRY_DOC_EMPTY)는 차감 없음/환급.
4. **오류 처리**: 401(키·IP·계정), 포인트 부족, 429(동시 처리 한도 — 잠시 후 재시도), 503 점검(Retry-After), 408/180초 초과. 자료표 생성은 계속하고 경고 1줄만 남긴다.
5. **개인정보**: `publish_resident_no=false` 유지. PDF 는 `data_raw/`(git 제외)에만, 응답 원문·키는 로그 금지.
6. **키 보관**: 환경변수 `APICK_API_KEY`. 허용 IP 제한 기능이 있으므로 서버에서 쓸 때 IP 등록 필요.

## 4. 위험·불확실
- 스크래핑 대행 구조(에이픽이 인터넷등기소를 대신 조회): 등기소 화면 변경·점검 시 일시 중단 가능.
- 문서 불일치: 접수 예제 코드는 응답을 파일로 저장하지만 본문은 JSON(job_id)이라 설명한다 → 실제 응답으로 확인 필요.
- 요금: 1,300P 는 등기소 수수료 인상(2026-11-23, 열람 700→1,100원) 반영 후 가격으로 보이나 공지로 확인 필요.

## 5. 대안 비교(요약)
| 방식 | 초기 | 건당 | 비고 |
|---|---|---|---|
| PDF 첨부(현재) | 0 | 등기소 1,100원(직접 결제) | 사람이 인터넷등기소에서 받아 첨부 |
| 에이픽 | 0(충전 5.5만~) | 약 1,340원 | 건당, 기본료 없음 |
| 하이픈 TR슬림 | 0 | 월 10만 원 + 건당 | 건수 많을 때 견적 |
| CODEF | 데모 무료 | 견적 | 월 구독 |
| 직접 스크래핑 | 개발 1~2주 | 1,100원 | 보안 프로그램·약관·유지보수 부담, 비권장 |
