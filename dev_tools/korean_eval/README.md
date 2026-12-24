<!--
SPDX-License-Identifier: Apache-2.0
-->

# 한국어 평가 세트 (`korean_eval`)

한국 중소기업 DB에서 한국어 모드가 얼마나 잘 동작하는지 재는 도구입니다.
가상 유통사 DB(`korean_smb`, 14개 테이블)와 한국어 질문 50개, 정답 SQL, 채점기로 구성됩니다.
q01–q30은 기본, q31–q50은 더 어려운 한국어 사례입니다.
고객사 DB 없이 같은 조건으로 반복 측정할 수 있어서, 패치 전후를 숫자로 비교할 때 씁니다.

## 무엇을 시험하나

| 특징 | 예 |
|---|---|
| 영문 약어 컬럼 + 한글 주석 | `TB_ITEM.PUR_PRC` → `매입단가` |
| 한글 테이블·컬럼명 | `직원.주민등록번호`, `월별_매출목표` |
| 주석 없는 영문 테이블 | `ad_spend.channel = 'naver_sa'` |
| 주석에만 설명된 코드값 | `CUST_GB` `01:개인, 02:법인`, `TAX_GB` `1:과세, 2:면세` |
| 문자열 날짜 | `REG_DT` `CHAR(8)` `YYYYMMDD`, `SHIP_DT` `YYYY.MM.DD` |
| 한글 값 + 조사 | "쿠팡에서", "카카오페이로", "서울인" |
| 개인정보 컬럼 | 이름, 휴대폰, 주소, 마스킹된 주민등록번호 (모두 가짜 값) |
| 선언되지 않은 관계 | PK만 있고 FK는 없음 (실제 국내 중소기업 DB처럼) |
| 공통코드 테이블 | `TB_RTN.RTN_RSN_CD` → `TB_COMM_CD(grp_cd='RTN_RSN')` |
| 로마자 한국어 이름, 주석 없음 | `TB_GEORAECHEO.GEORAECHEO_NM`, `TB_MAEIP.MAEIP_ILJA` |
| 상대 날짜·한국어 금액 단위 | "지난달", "3만원 이상", "1억 원 넘게" |
| 띄어쓰기·별칭 | "스마트 스토어", "씨제이대한통운", "N페이", "VAT" |

질문마다 태그가 붙어 있어 결과를 특징별 정답률로도 볼 수 있습니다(`questions.py` 상단 참고).

## 1. 픽스처 DB 만들기

```bash
python3 -I dev_tools/korean_eval/generate_fixture.py
```

`build/korean_smb_postgres.sql`, `build/korean_smb_mysql.sql`가 생깁니다. 시드가 고정이라 항상 같은 데이터입니다.

```bash
docker run -d --name ko-eval-pg -e POSTGRES_PASSWORD=koeval -e POSTGRES_DB=korean_smb -p 55432:5432 postgres:17
docker exec -i ko-eval-pg psql -q -U postgres -d korean_smb < dev_tools/korean_eval/build/korean_smb_postgres.sql
```

MySQL/MariaDB 커넥터(주석 수집 등)를 시험할 때만:

```bash
docker run -d --name ko-eval-maria -e MARIADB_ROOT_PASSWORD=koeval -e MARIADB_DATABASE=korean_smb -p 53306:3306 mariadb:11.6.2
docker exec -i ko-eval-maria mariadb -uroot -pkoeval --default-character-set=utf8mb4 korean_smb < dev_tools/korean_eval/build/korean_smb_mysql.sql
```

## 2. 정답 만들기

```bash
python3 -I dev_tools/korean_eval/run_eval.py gold
```

## 3. 앱에 연결하고 컴파일

0. 모델 설정을 확인합니다. OpenRouter로 Claude Haiku 5.5를 쓰는 예:

   ```
   LLM_OPENAI_COMPATIBLE=1
   LLM_REASONING_EFFORT=low
   REASONING_ENDPOINT=https://openrouter.ai/api/v1
   REASONING_MODEL=anthropic/claude-haiku-5.5
   NON_REASONING_ENDPOINT=https://openrouter.ai/api/v1
   NON_REASONING_MODEL=anthropic/claude-haiku-5.5
   ```

   임베딩·리랭킹(`EMBED_*`, `RERANK_*`)은 NVIDIA 키를 그대로 씁니다. 다른 임베딩 모델을 쓰려면
   `EMBED_DIMENSIONS`를 그 모델의 차원에 맞추고 수집을 다시 합니다(`.env.example` 참고). 키를 넣은 뒤 아래로 30초 안에 점검합니다.

   ```bash
   uv run --no-sync python dev_tools/korean_eval/check_llm.py
   ```

1. `.env`에 `AUTO_ONTOLOGY_LANGUAGE=ko`를 넣고 스택을 띄웁니다.
2. 연결 문자열 `postgresql://postgres:koeval@host.docker.internal:55432/korean_smb`로 연결합니다.
   앱을 도커 밖에서 돌리면 `localhost:55432`.
3. 시맨틱 레이어를 컴파일합니다.
4. 사용자 메뉴 → **API Tokens**에서 토큰을 만듭니다.

## 한 번에 돌리기

```bash
dev_tools/korean_eval/run_once.sh <이름> [q31 q32 ...]   # 수집 → 컴파일 → 질문 → 채점, build/runs/<이름>/
```

모델 비교가 필요할 때만 `bakeoff.sh <model> ...`을 씁니다.

## 4. 질문하고 채점하기

```bash
export AUTO_ONTOLOGY_API_TOKEN=...
python3 -I dev_tools/korean_eval/run_eval.py ask      # 이어서 실행 가능, --only q01 q02, --force
python3 -I dev_tools/korean_eval/run_eval.py score    # build/report.md
python3 -I dev_tools/korean_eval/run_eval.py terms    # build/terms.md: 테이블별 한국어 Term 이름
```

API 토큰 없이 FastAPI(3001)에 바로 물을 때는 서버와 같은 `AUTH_SECRET`을 환경 변수로 넣어야 합니다. 넣지 않으면 401이 납니다.

`score`는 앱이 만든 SQL을 픽스처 DB에서 **읽기 전용 트랜잭션**으로 다시 실행해 정답과 비교합니다.
행 수가 같고 정답의 모든 열이 예측 결과의 서로 다른 열과 값이 같으면 정답입니다.
열 이름·순서·추가 열은 따지지 않고, 1,000 이상의 숫자는 정수로, 그보다 작은 숫자는 소수 둘째 자리로 맞춰 비교합니다.

## 키 없이 경로와 속도만 확인하기

모델 키가 없어도 수집, 컴파일, 질문, 채점까지 실제 서버로 돌려 볼 수 있습니다.
`local_models.py`가 모델 자리를 대신합니다. 임베딩은 글자 조각을 해시한 벡터이고,
대화 모델은 "한 번 검색하고 첫 테이블의 행 수를 제출"하는 정해진 동작만 합니다.
그래서 **정답률은 0이 정상**이고, 이 실행으로 보는 것은 모델을 뺀 나머지 경로가
오류 없이 도는지와 코드 자체가 쓰는 시간입니다.

```bash
python3 -I dev_tools/korean_eval/local_models.py --port 8765 &
# .env: DEFAULT_MODELS_ENDPOINT와 EMBED_ENDPOINT를 http://127.0.0.1:8765/v1로, EMBED_DIMENSIONS=256
```

전체 순서와 통과 기준은 [.claude/skills/verify/SKILL.md](../../.claude/skills/verify/SKILL.md)에 있습니다.

| 도구 | 재는 것 |
|---|---|
| `bench_retrieve.py --out a.json` / `--compare a.json` | 질문 103개를 검색 한 번씩 돌린 시간, 검색당 임베딩 요청 수, 바뀐 검색 결과 |
| `bench_filtered_search.py` | 4만 행짜리 가상 카탈로그에서 라벨별 검색이 돌려준 행 수와 재현율, 빈 검색 수 (`--plain-scan`은 인덱스 기본 동작). `--dimensions`는 쓰는 임베딩 모델의 폭으로 준다: 폭에 따라 Postgres가 고르는 실행 계획이 달라진다 |
| `run_eval.py ask --jobs 4` 뒤 `score` | 질문당 시간과 2초 넘게 걸린 질문 수(작업 프로세스가 새로 뜨기를 기다린 질문) |
| `server_memory.sh` | 떠 있는 서버와 작업 프로세스가 쓰는 메모리 합계(`total pss`)와 프로세스별 단독 사용량(`private`). 리눅스 전용 |

## 어려운 시험지

실제 회사 DB는 컬럼 설명이 없는 경우가 많습니다. `korean_bare`는 같은 데이터에서 설명을 모두 지우고 테이블 4개를 `tb_banpum`, `tb_jikwon` 같은 로마자 이름으로 바꾼 DB입니다. 질문 53개(`questions_hard.py`)에는 줄임말, 오타, 구어체 금액, 이어 묻기, 데이터에 없는 것을 묻는 질문이 들어 있습니다.

```bash
psql -d postgres -c 'CREATE DATABASE korean_bare TEMPLATE korean_smb'
psql -d korean_bare -f dev_tools/korean_eval/bare_variant.sql
# CONNECTION_STRINGS를 korean_bare로 바꾸고 수집, 컴파일한 뒤
export KOREAN_EVAL_PSQL="psql <korean_bare 연결 문자열>"
python3 -I dev_tools/korean_eval/run_eval.py --hard gold
python3 -I dev_tools/korean_eval/run_eval.py --hard ask --target-db korean_bare --jobs 6
python3 -I dev_tools/korean_eval/run_eval.py --hard score
```

`dev` 25개는 엔진을 고칠 때 보는 질문이고, `test` 28개는 점수만 재는 질문입니다. `test`의 답을 보고 엔진을 고치면 점수를 믿을 수 없게 됩니다.
이어 묻기는 대화를 저장하므로 사용자가 필요합니다. API 토큰을 쓰지 않으면 `frontend."user"`에 있는 id를 `KOREAN_EVAL_USER`로 넣으세요.

## 주의

- 결과는 LLM과 임베딩 모델에 따라 달라집니다. 비교할 때는 모델을 고정하고, 같은 커밋에서 두세 번 돌려 편차를 확인하세요.
- `build/`는 생성물이라 커밋하지 않습니다.
- 개인정보 판정 기대값(`expectations.PII_COLUMNS`)은 지금은 UI에서 눈으로 확인합니다.
