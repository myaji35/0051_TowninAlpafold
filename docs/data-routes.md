# ISS-412 데이터 조사 경로

현재 이 저장소에는 `DATA_GO_KR_KEY` 또는 `DATA_GOV_API_KEY`가 설정되어 있지 않으면 아래 공공데이터 API를 사용할 수 없다. 이 경우 스크립트는 값을 추정하지 않고 `null`/빈 배열과 실패 사유를 저장하며 `marker`를 `unavailable`로 표시한다.

| 용도 | 엔드포인트 | 무엇을 얻는가 | 키 | 현재 상태 | 대안 |
|---|---|---|---|---|---|
| 건축물대장 표제부 | `http://apis.data.go.kr/1613000/BldRgstHubService/getBrTitleInfo` | 건물명, 지상·지하층수, 사용승인일, 연면적, 주용도 | 필요 (`serviceKey`) | API 가용, 키 없이는 사용 불가 | 세움터 열람 또는 지자체 건축물대장 확인 |
| 건축물대장 전유부 | `http://apis.data.go.kr/1613000/BldRgstHubService/getBrExposInfo` | 호명칭, 전유면적, 층 | 필요 (`serviceKey`) | API 가용, 키 없이는 사용 불가 | 집합건축물대장 전유부 직접 열람 |
| 분양 아파트 | `https://api.odcloud.kr/api/ApplyhomeInfoDetailSvc/v1/getAPTLttotPblancDetail` | 공고·주택명, 소재지, 공급규모, 공고일, 시행사 | 필요 (`serviceKey`) | API 가용, 키 없이는 사용 불가 | 청약홈 모집공고 검색 |
| 분양 오피스텔·도시형·상업 | `https://api.odcloud.kr/api/ApplyhomeInfoDetailSvc/v1/getUrbtyOfctlLttotPblancDetail` | 공고·주택명, 소재지, 공급규모, 공고일, 시행사 | 필요 (`serviceKey`) | API 가용, 키 없이는 사용 불가 | 청약홈 모집공고 검색 |
| 분양 무순위·잔여 | `https://api.odcloud.kr/api/ApplyhomeInfoDetailSvc/v1/getRemndrLttotPblancDetail` | 잔여세대 관련 공고 정보(공실 원인 단서) | 필요 (`serviceKey`) | API 가용, 키 없이는 사용 불가 | 청약홈 무순위/잔여세대 공고 확인 |
| 폐기된 건축물대장 서비스 | `BldRgstService_v2` | 사용하지 않음 | 해당 없음 | 폐기됨 | `BldRgstHubService` 사용 |

건축물대장은 먼저 `scripts/fetch_vworld.py`로 주소를 조회하고 `refined.structure.level4AC`의 10자리 법정동코드를 `sigunguCd` 5자리와 `bjdongCd` 5자리로 나눈다. 다만 현행 VWorld 스크립트의 저장 JSON에 이 구조가 없으면 건축물대장 조회를 중단하고 실패를 기록한다.

분양정보는 세 API를 모두 조회하며, 무순위·잔여 결과에는 `is_remainder: true`를 별도로 기록한다. 모든 HTTP 요청의 제한 시간은 15초다.
