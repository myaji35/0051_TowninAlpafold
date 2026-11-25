<!-- ISS-429 fable 기획 (2026-11-26) -->
# 주소 → 1차 타당성 검토 양식(1~8) 출력 — 구현 계획 (ISS-429)

코드와 기존 산출물을 읽고 세운 계획이다. 테스트와 실조회는 돌리지 않았다. 아래 법령 조문·세율은 기억에 근거한 것이라, 구현 전에 법제처 원문 대조가 필요하다.

## 0. 현재 상태에서 확인한 것

- `/Volumes/GH_APFS/0051_TowninAlpafold/feasibility/cli.py`의 `main()`은 주소 모드에서 `_missing_inputs()`가 하나라도 있으면 `render_incomplete()`로 빠진다. 주소만 주면 자산유형·사업방식·매입가·운영수입이 모두 없으므로 항상 미완성 페이지가 나온다.
- 주소만으로 이미 확보되는 값은 필지·면적·지목·공시지가·용도지역·지구·지구단위계획·법정 건폐율/용적률·건축물대장 표제부/층별·주변 실거래다. 역삼동 678-8 기존 출력의 조회 내역 5종이 모두 ok였다.
- `fetch.land_use()`는 저촉 여부가 담긴 `designations`를 반환하지만 `autofill()`이 버린다. 3번 절에 필요하다.
- `fetch.land_characteristics()`는 5개 필드만, `building_register()`는 표제부 8개 필드만 꺼낸다. 도로접면·주차·승강기·구조 등은 응답에 있을 것으로 보이나, 캐시에 원본 응답이 없어 필드명은 확인하지 못했다.
- `_lookup()` 캐시는 operation 이름이 키다(`"land"`, `"building"`). 필드를 늘리면 `"land:v2"`, `"building:v2"`로 올려야 옛 캐시가 새 필드 없이 반환되지 않는다.
- '가정' 금지 위반이 이미 있다. `_missing_inputs()`의 라벨 "운영 수입 가정"이 미완성 페이지에 그대로 출력되고, 이 경로에는 `"가정" not in report` 검사가 없다.
- `render._document()`는 제목 "프로젝트 타당성분석 자료표"가 하드코딩이다.
- 등기부는 `--registry` 1통만 받는다. `parse_registry_text()`가 `kind`(land/building)를 판별한다.
- `data_raw/`는 `.gitignore` 26행으로 제외되어 있어 업로드 PDF를 그 아래 두면 된다.

## 1. 핵심 결정(추천)

| 결정 | 추천 | 이유 |
|---|---|---|
| 출력 파일 | 새 양식은 `review.{html,pdf,json}` 별도 파일, 기존 `feasibility.*`는 그대로 | 678-8 프리셋 회귀 금지. 기존은 A4 1장 원본 재현, 새 양식은 8절 여러 장으로 성격이 다름 |
| 생성 시점 | `--address`면 항상 `review.*`도 생성, `--input`은 기존대로 | 주소만 줘도 양식이 나와야 함 |
| 규칙표 위치 | `feasibility/rules/` 패키지에 코드 상수 | `zoning_rules.py`와 같은 방식 |
| 규칙값 신뢰 표시 | 항목마다 `basis`(법령·조문), `as_of`, `verified` | `verified=False`는 무조건 흐리게 |
| 웹 입력 | `http.server`, 127.0.0.1 고정 | 외부 공개 없음 |

출처 종류는 `"법령"` 하나만 추가한다. `render.FACT_SOURCES`에 넣되 `status == "ok"`(= `verified=True`)일 때만 진하게 나온다. 계산값은 기존 `_calculated()` 규칙 그대로 쓴다(재료가 전부 진한 값이면 진하게).

## 2. 양식 구조 — 절별 칸과 출처

표기: (a) 주소만으로 자동(진하게), (b) 규칙표·계산, (c) 흐리게 + 확보 조건.

**1. 등기부등본 써머리**
- (a) 없음. 인터넷등기소 자동 열람은 하지 않기로 한 기존 결정(ISS-425)을 유지한다.
- 첨부 시(진하게, 출처 "등기부(첨부 PDF)"): 표제부, 현 소유자·취득일·원인, 직전 거래가액, 살아있는 근저당 건수·채권최고액 합계, 권리제한. `render._registry_report()`의 행을 재사용한다.
- (c) 미첨부 시: 위 칸을 모두 흐리게 두고 "확보 조건: 인터넷등기소 토지·건물 등기사항증명서 글자 PDF 첨부". 토지/건물 두 열 중 첨부된 `kind` 쪽만 채운다.

**2. 건축물대장 써머리** (출처: 국토교통부 건축HUB)
- (a) 주용도, 사용승인일, 지상/지하 층수, 연면적, 건축면적, 건폐율, 용적률, 층별 면적·용도 표.
- (a, 확장) 구조, 높이, 주차대수(옥내외·자주식/기계식), 승강기, 대지면적, 건물명. 필드명은 실응답으로 확인하고, 없으면 흐리게 둔다.
- (b) 경과연수 = 오늘 − 사용승인일. 용적률 여유 = 법정 기준 용적률 − 대장 용적률.
- (c) 위반건축물 여부, 도면, 실제 용도 일치 여부는 "대장 원본 발급·현장 확인".

**3. 토지이용계획 써머리** (출처: 브이월드 토지특성·토지이용계획)
- (a) 지번, 면적, 지목, 공시지가(기준연도), 용도지역, 지구·구역 목록(포함/저촉/접함), 지구단위계획 유무.
- (a, 확장) 도로접면, 지형 고저·형상, 토지이용상황.
- (b) 법정 건폐율·기준 용적률(`zoning_rules.zoning_limits()`, 서울은 조례, 그 외는 국토계획법 시행령 상한). 최대 건축면적 = 면적 × 건폐율, 최대 지상연면적 = 면적 × 용적률. 공시지가 총액.
- (c) 지구단위계획 상한 용적률·높이·권장용도·건축선 → "지구단위계획 결정도·시행지침 확보". 일조·가로구역 높이 → "건축사 검토".

**4. 인허가 검토(호스텔·가족호텔·메디텔·일반숙박업·기타)** (규칙표)
- 4-1 업종별 요건 표. 행은 호스텔업, 가족호텔업, 의료관광호텔업(메디텔), 소형호텔업, 관광호텔업, 일반숙박업, 생활숙박업이다. 열은 근거법, 인허가 형태(등록/신고), 최소 객실 수, 객실 면적, 필수 시설, 건축물 용도(건축법 시행령 별표1 제15호), 주체 요건이다.
  - 근거: 관광진흥법 제3조·제4조, 같은 법 시행령 제2조·제5조 별표1(등록기준). 공중위생관리법 제2조·제3조, 시행령 제4조(숙박업 세분). 의료 해외진출 및 외국인환자 유치 지원에 관한 법률 제6조.
  - 초기값(원문 대조 전까지 `verified=False`): 관광호텔 30실 이상, 가족호텔 30실·19㎡·취사시설, 소형호텔 20~29실, 호스텔 객실 수 기준 없음·공동 샤워/취사·교류시설, 메디텔 20실·19㎡.
  - 메디텔 주체 요건(연간 외국인환자 유치 실적 기준)은 개정이 잦아 수치를 넣지 않고 흐리게 "시행령 별표1 현행본 확인"으로 둔다.
- 4-2 이 필지에서의 허용 여부. 용도지역 × 숙박시설 종류 매트릭스로, 근거는 국토계획법 시행령 제71조 별표2~22와 시·군 조례다.
  - 값은 "가능 / 조건부(조건문) / 불가" 3단계. 조회된 용도지역(진하게) × 규칙 = 판정.
  - 상업지역의 주거지역 경계 이격거리, 준주거의 생활숙박 조건, 관광진흥법상 사업계획 승인 특례는 조문 번호를 원문 확인 후 기재한다.
- 4-3 자동 감지 경고. 지구·구역 목록에 "교육환경보호구역"이 있으면 교육환경 보호에 관한 법률 제8조·제9조 금지행위 심의 대상으로 표시한다. 지구단위계획이 있으면 "불허용도 확인"을 띄운다.
- 4-4 기존 건물 용도변경. 대장 주용도(진하게) → 숙박시설 변경 시 건축법 제19조 시설군 비교로 허가/신고/기재변경을 판정한다.
- (c) 주차 대수(주차장법 시행령 별표1과 조례), 소방(다중이용업·스프링클러), 장애인 편의시설, 정화조 용량은 흐리게 "건축사·소방 검토".

**5. 공사비용 측정**
- (a→b) 물량은 진하게: 현 연면적(대장), 법정 최대 지상연면적(3번 계산값).
- (b) 단가표: 신축(호텔/근린생활/오피스)과 리모델링(대수선/인테리어)의 ㎡당·평당 하한~상한.
  - 공사비 단가는 공공 API·법정 근거가 없으므로 전부 흐리게 처리하고, 계산 결과(물량 × 단가)도 흐리게 된다.
  - 상수마다 출처·기준일 문자열을 필수로 넣는다. 초기 수치는 대표님 확인값으로 넣고, 없으면 "단가 미확보(시공사 견적 2곳 확보)" 칸만 낸다.
- (c) 철거비, 설계·감리비율, 예비비, 지하 굴착, FF&E는 "입력하면 계산됨". assumptions에 `construction`이 있으면 `calc.calculate()`의 `costs`를 표시한다.

**6. 수지분석·은행대출검토**
- 주소만일 때: 사업비·월 손익·수익률 3종·자금조달 표의 틀을 그대로 내고 값 칸은 흐리게 "입력하면 계산됨(매입가, 객실 수·객단가·가동률 또는 임대료, 대출 조건)".
- 주소만으로 채워지는 담보 참고값: 공시지가 총액(진하게), 주변 실거래 중위 토지평당가 × 대지면적(진하게, 계산식 명기, `calc.trade_comparison()` 재사용), 등기부 첨부 시 선순위 채권최고액.
- (c) LTV·금리·RTI/DSCR 기준은 법령이 아닌 금융권 내규이므로 수치를 싣지 않고 "은행 탁상감정·여신 상담 결과 입력"으로 둔다. 매입가·대출액 입력 시 LTV·이자보상배율 산식만 계산한다.
- assumptions가 완비되면 기존 `calculate()`/`check()` 결과를 표시한다. 내용은 `feasibility.html`과 같고 배치만 절 형식이다.

**7. 매각·통임대·밸류업·기타**
- 매각: 주변 상업업무용 실거래 표와 환산가(진하게). 목표 매각가·Cap rate는 입력칸이고, `exit` 입력 시 `result["exit"]`를 쓴다.
- 통임대: 임대료 공공자료가 없으므로 흐리게 "인근 임대 시세·임차의향서 확보", 입력 시 계산.
- 밸류업: 용적률 여유와 증축 가능 연면적(진하게), 경과연수(진하게), 4번 용도변경 가능 업종 요약. 리모델링 특례 연한(건축법 시행령 제6조)은 원문 확인 후 표기.
- 기타: 검산 경고 C1~C14, 공공데이터 조회 내역(`render._lookup_notes()`).

**8. 세금검토·절세방안** (규칙표, 2026년 기준)

| 구분 | 내용 | 근거 | 초기 상태 |
|---|---|---|---|
| 취득세(유상, 농지 외) | 4% + 농특세 0.2% + 지방교육세 0.4% = 4.6% | 지방세법 제11조·제151조, 농어촌특별세법 제5조 | 원문 대조 후 진하게. 기존 `Acquisition.tax_rate=0.046`과 일치 |
| 취득세(신축 원시취득) | 2.8% + 0.2% + 0.16% = 3.16% | 지방세법 제11조 | 원문 대조 후 진하게 |
| 대도시 법인 중과 | 세율·중과 제외 업종에 숙박업 포함 여부 | 지방세법 제13조, 시행령 제26조 | 흐리게(확인 필요) |
| 재산세 | 건축물 0.25%, 별도합산 토지 0.2~0.4%, 공정시장가액비율 70%, 도시지역분 0.14%, 지방교육세 20% | 지방세법 제110~112조·제151조 | 원문 대조 후 진하게 |
| 종합부동산세(별도합산 토지) | 80억 공제, 0.5~0.7% | 종합부동산세법 제13조·제14조 | 원문 대조 후 진하게 |
| 양도소득세(개인) | 누진 6~45%, 단기 보유 중과, 장기보유특별공제 | 소득세법 제95조·제104조 | 구조만 표기, 수치는 흐리게 |
| 법인세 | 구간·세율 | 법인세법 제55조 | 흐리게. 2025년 말 세율 개정 반영 여부를 확인하지 못함 |
| 부가가치세 | 건물분 10%, 토지 면세, 포괄양수도 | 부가가치세법 제10조·제26조·제29조 | 구조만 표기 |

- (b) 계산: 토지분 재산세 개략 = 공시지가 총액 × 70% × 누진세율(진하게). 건물분은 시가표준액이 없어 흐리게. 매입가 입력 시 취득세액.
- 절세방안은 금액 없는 체크리스트로 흐리게 낸다: 포괄양수도, 토지·건물 가액 안분, 개인/법인 취득 주체, 대도시 중과 해당 여부, 지자체 감면 조례. 하단에 "세무사 확인 전 참고용".

## 3. 구현 단계(Codex 위임 단위 3단계)

### 단계 1 — 규칙표와 조회 필드 확장 (출력 변화 없음)

신규 파일
- `feasibility/rules/__init__.py`
- `feasibility/rules/lodging.py`: `LODGING_TYPES`, `ZONE_PERMISSION`, `lodging_requirements()`, `zone_permission(zoning, address)`, `use_change(main_use)`, `special_zone_flags(designations)`.
- `feasibility/rules/tax.py`: `ACQUISITION`, `PROPERTY_TAX`, `COMPREHENSIVE`, `TRANSFER`, `acquisition_tax(price, kind)`, `land_property_tax(official_total)`.
- `feasibility/rules/cost.py`: `UNIT_COSTS`(모두 `verified=False`), `cost_range(area_m2, kind)`.
- `tests/test_feasibility_rules.py`

수정 파일
- `feasibility/fetch.py`: `land_characteristics()`에 도로접면·지형·이용상황 추가(operation `"land:v2"`). `building_register()`에 구조·높이·주차·승강기·대지면적·건물명 추가(operation `"building:v2"`).
- `feasibility/autofill.py`: `references["land_use"]`에 `designations` 보존, 새 필드를 `site`/`building`에 복사. `model.Site`/`model.Building`에 없는 키는 `load_property()`에서 걸리므로 `references` 아래에 둔다.

완료 기준
- 기존 131개 테스트 통과.
- 모든 규칙 항목에 `basis`·`as_of`·`verified` 키가 있다.
- `zone_permission("일반상업지역", 서울주소)`와 `("제2종일반주거지역", …)` 판정이 기대값과 같다.
- 취득세 합계가 0.046이다.
- 678-8 프리셋으로 만든 `feasibility.json`이 변경 전과 같다(`property`·`references`의 새 키 추가만 허용). 변경 전 출력을 기준본으로 저장해 비교한다.
- `rules/` 문자열에 '가정'이 없다.

### 단계 2 — 검토 양식 생성 (`review.*`)

신규 파일
- `feasibility/review.py`: `build_review(data, summary, result=None, warnings=None)`가 8절 dict를 반환한다. 각 칸은 `{label, value, source}`다. dataclass가 아닌 dict(`autofill()` 반환값)로 동작해야 한다. `meta.asset_type`이 없어 `load_property()`를 쓸 수 없기 때문이다.
- `feasibility/render_review.py`: `render_review(review)`가 HTML을 반환한다. `render.py`의 `_cell`, `_rows`, `_section`, `_table`, `_grid`, `_registry_report`, `_lookup_notes`, `_legend`, `CSS`를 재사용하고, 절마다 `<h2>1. 등기부등본 써머리</h2>`와 인쇄용 페이지 나눔 CSS를 덧붙인다.
- `tests/test_feasibility_review.py`

수정 파일
- `feasibility/render.py`: `_document(project, main, checks, scripts, title="프로젝트 타당성분석 자료표")`로 제목 인자 추가(기본값 유지), `FACT_SOURCES`에 `"법령"` 추가.
- `feasibility/cli.py`: 본체를 `generate(address=None, input_path=None, assumptions=None, registry=None, photo=None, refresh=False, out=None, pdf=True) -> Path`로 추출하고 `main()`은 인자 해석 후 호출만 한다. 주소 모드면 `review.html`/`review.json`/`review.pdf`를 추가로 쓴다. `_missing_inputs()` 라벨 "운영 수입 가정"은 "운영 수입 입력값"으로 바꾼다.

완료 기준
- 주소만(API 모의 응답): `review.html`에 "1. 등기부등본 써머리"~"8. 세금검토"가 순서대로 있고, 6절에 "입력하면 계산됨"이 `class="not-got"`로 있으며, 용도지역·공시지가가 `class="got"`다.
- 키 없음: 종료코드 0, 8절 모두 출력, 조회 칸은 "미확보(VWORLD_API_KEY 미설정)".
- 등기부 TXT 첨부 시 1절 소유자·근저당이 진하게, 미첨부 시 "확보 조건" 문구.
- assumptions 완비 시 6절 금액이 `feasibility.json`의 `costs.total`·`yields`와 일치.
- `verified=False` 규칙값은 반드시 `not-got`(전수 검사).
- `"가정" not in review.html`, `class="badge"`와 `<small`이 없다.
- 기존 `feasibility.html` 동일성(단계 1 기준본)과 기존 테스트 전부 통과. 주소만 케이스의 `status == "incomplete"`도 그대로다.

### 단계 3 — 로컬 웹 입력 화면

신규 파일
- `feasibility/web.py`: `ThreadingHTTPServer(("127.0.0.1", port))`, 실행은 `python3.12 -m feasibility.web [--port 8765]`.
  - `GET /`: 주소 칸, 등기부 PDF 선택, 생성 버튼, 최근 생성 목록.
  - `POST /generate?address=…`: 본문은 PDF 원본 바이트(선택). 브라우저에서 `fetch(url, {body: file})`로 보내면 multipart 해석이 필요 없다. `cgi` 모듈은 3.13에서 삭제되므로 쓰지 않는다. 저장 위치는 `data_raw/feasibility/uploads/<slug>/registry.pdf`, 크기 상한 20MB, `%PDF` 머리 확인.
  - `generate()` 호출 후 `{"html": "/out/<slug>/review.html", "pdf": …}` 응답.
  - `GET /out/<slug>/<file>`: `data_raw/feasibility/out` 아래만 제공. `resolve()` 후 상위 경로 검사, 파일명은 허용 목록(`review.*`, `feasibility.*`).
  - 생성 오류는 화면에 한국어 메시지로 표시한다(`parser.exit` 대신 예외 → 400/500 JSON).
- `tests/test_feasibility_web.py`

수정 파일
- `docs/plans/2026-11-25-property-feasibility.md`에 사용법·결정 사항 추가.

완료 기준
- 임의 포트로 띄워 `GET /` 200(주소 칸 포함), `POST /generate`(모의 조회, `pdf=False`) 200 후 반환 경로 `GET` 200.
- `/out/../../.env` 요청 404, 바인딩 주소가 `127.0.0.1`.
- PDF가 아닌 본문 400, 빈 주소 400.
- 실물 확인: 브라우저에서 "서울 강남구 역삼동 678-8" 입력 → `review.html` 8절과 `review.pdf` 페이지 넘김 확인.

## 4. 주의사항

- 기존 `feasibility.html` 회귀: 단계 1 시작 전 기준본을 떠 두고 매 단계 비교한다. `render.py` 변경은 `_document` 제목 인자와 `FACT_SOURCES` 한 줄로 제한한다.
- 캐시: operation 이름을 올리지 않으면 678-8/826-7의 옛 캐시가 새 필드 없이 ok로 반환되어 2·3절 확장 칸이 비게 된다.
- 표제부 누락: `building_register()`는 `unavailable`이 있으면 캐시를 쓰지 않는다. 새 필드가 응답에 없어도 `unavailable`에 넣지 말 것(매번 재조회됨).
- 다필지: `autofill()`은 대표 필지 1개만 조회한다. 양식 3절에 "입력 지번 1필지 기준"을 명기한다.
- 법령 수치: 구현자가 넣은 초기값은 전부 `verified=False`로 시작하고, 대표님 또는 검수 단계가 법제처 원문을 대조한 항목만 `True`로 바꾼다. 이 전환은 별도 커밋으로 남긴다.
- 판정 문구는 "가능/불가" 단정 대신 "용도지역 기준 가능 — 조례·지구단위계획 확인"처럼 조건을 붙인다.
- 등기부 PDF는 개인정보다. `uploads/`는 `data_raw/` 아래에만 두고, 응답·`review.json`에 원문을 넣지 않는다(기존 `_redact` 유지).

## 5. 하지 않는 것(범위 밖)

- 인터넷등기소 자동 열람·결제, 건축물대장 원본 PDF 발급 자동화.
- 지구단위계획 결정도·시행지침 해석, 일조·사선·가로구역 높이 계산, 건축 규모 검토 도면.
- 공사비 견적 산출(단가표 범위 표시와 입력값 곱셈까지만), 감정평가, 은행별 대출 한도·금리 추정.
- 임대료·객단가·가동률 자동 추정, 한국부동산원 임대동향 연동.
- 세액 확정 계산(양도세·법인세 시뮬레이션), 절세 구조 설계. 체크리스트와 세율표까지만 한다.
- 다필지 합필 조회, 토지/건물 등기부 2통 동시 첨부(`--registry` 다중)는 후속 이슈로 둔다.
- 외부 공개 배포, 로그인, 다중 사용자, 생성 이력 DB.
- 기존 `feasibility.html` 배치 변경.

### Critical Files for Implementation
- /Volumes/GH_APFS/0051_TowninAlpafold/feasibility/cli.py
- /Volumes/GH_APFS/0051_TowninAlpafold/feasibility/render.py
- /Volumes/GH_APFS/0051_TowninAlpafold/feasibility/autofill.py
- /Volumes/GH_APFS/0051_TowninAlpafold/feasibility/fetch.py
- /Volumes/GH_APFS/0051_TowninAlpafold/feasibility/zoning_rules.py

## 사용법

저장소 루트에서 주소를 입력해 기존 자료표와 8절 검토 양식을 생성한다.

```bash
python3.12 -m feasibility.cli --address "서울특별시 강남구 역삼동 678-8"
```

선택 입력은 `--assumptions feasibility/presets/yeoksam_hotel_mg_2026-11-24.json`과 `--registry /path/to/registry.pdf`로 전달한다. HTML과 JSON만 필요하면 `--no-pdf`를 붙인다. 기존 `--input` 모드는 `feasibility.*`만 생성한다.

웹 화면은 저장소 루트에서 실행한다.

```bash
python3.12 -m feasibility.web --port 8765
```

브라우저에서 `http://127.0.0.1:8765`를 열어 주소를 입력한다. 프리셋과 등기부 PDF(최대 20MB)는 선택 사항이다. 생성 후 화면에서 검토 양식을 미리 보거나 PDF를 내려받을 수 있다. 서버는 로컬 주소에만 바인딩한다. 업로드 원본은 `data_raw/feasibility/uploads/`, 산출물은 `data_raw/feasibility/out/` 아래에 저장한다.
