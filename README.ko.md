<!--
SPDX-License-Identifier: Apache-2.0
-->

# Auto Ontology 한국어판

[NVIDIA Auto Ontology](https://github.com/NVIDIA/auto-ontology)의 비공식 한국어판입니다.
Auto Ontology는 데이터베이스의 테이블과 컬럼에서 업무 용어 사전(온톨로지)을 자동으로 만들고, 그 사전을 바탕으로 자연어 질문에 SQL로 답하는 오픈소스 엔진입니다.

- 기준 원본: `NVIDIA/auto-ontology`의 `a460529d` (2026-12-22)
- 라이선스: Apache-2.0 (원본과 같음)
- NVIDIA와 관계없는 개인 프로젝트이며, NVIDIA가 보증하지 않습니다.

## 원본과 무엇이 다른가

| 영역 | 한국어판에서 하는 일 |
|---|---|
| 화면 | 화면 문구 1,300여 개를 한국어로 보여 줍니다. 날짜는 `2026. 12. 23.`, 차트 숫자는 만·억 단위와 원화로 표시합니다. |
| 용어 만들기 | 한글 컬럼 주석으로 한국어 용어와 표시 이름을 만들고, 영문 이름과 물리 테이블 이름은 동의어로 남깁니다. |
| 공통코드 | 컬럼 주석에서 공통코드 테이블을 찾아 `01=단순변심, 02=상품불량`처럼 코드의 뜻을 설명에 붙입니다. |
| 검색 | "매출액은", "고객별"처럼 조사와 접미사가 붙은 말도 찾습니다. |
| 질문과 답변 | 답변을 한국어로 씁니다. "지난달", "3만원 이상", "(주)" 표기, 띄어쓰기 차이를 처리하는 지침을 에이전트에 줍니다. "오늘"은 서버 시계가 아니라 한국 시간으로 읽습니다(`AUTO_ONTOLOGY_TIMEZONE`으로 변경). |
| 답변 검사 | 답변에 나온 숫자를 결과와 비교하는 검사가 "587건은", "1.2억"처럼 한글이 붙은 숫자에서도 동작합니다. |
| 개인정보 | 주민등록번호, 휴대폰, 사업자등록번호 같은 한국 개인정보 컬럼을 규칙으로 찾습니다. |
| MySQL/MariaDB | 테이블과 컬럼 주석을 읽습니다. |
| 평가 | 한국 유통사를 흉내 낸 가짜 DB와 한국어 질문 103개로 정답률을 잽니다. [dev_tools/korean_eval](./dev_tools/korean_eval/README.md) |

한국어 설정을 끄면 엔진과 화면은 원본의 영어 동작으로 돌아갑니다.

## 설치

원본의 [Quickstart](./README.md#quickstart)와 같고, 저장소 주소와 `.env`만 다릅니다.

```bash
git clone https://github.com/yulmucoffee/auto-ontology.git && cd auto-ontology
cp .env.example .env
```

`.env.example`에는 한국어 설정이 이미 켜져 있습니다.

```dotenv
AUTO_ONTOLOGY_LANGUAGE=ko
NEXT_PUBLIC_UI_LOCALE=ko
NEXT_PUBLIC_NUMBER_LOCALE=ko-KR
NEXT_PUBLIC_CURRENCY=KRW
```

`DEFAULT_MODELS_API_KEY`, `AUTH_SECRET`, `POSTGRES_PASSWORD`, `CONNECTION_STRINGS`, 관리자 비밀번호를 자신의 값으로 바꾼 뒤 실행합니다.

```bash
docker compose up -d --build
```

<http://localhost:3000>에 로그인하고 **설정 → 환경 설정**에서 시맨틱 컴파일을 켜면 용어를 만들기 시작합니다.

`NEXT_PUBLIC_`으로 시작하는 값은 화면을 빌드할 때 들어갑니다. 바꿨다면 `docker compose up -d --build`로 다시 빌드하세요. Docker 없이 `frontend`에서 직접 빌드할 때는 루트 `.env`의 값을 그대로 읽습니다.

## 아직 확인하지 못한 것

- 정답률은 가짜 유통사 데이터로만 쟀습니다(2026-12-23, 작은 상용 모델, 각 2회).

  | 시험지 | 개선 전 | 개선 후 |
  |---|---|---|
  | 기본 50문제 | 47, 47 | 47, 48 |
  | 컬럼 설명을 지운 DB, 줄임말·오타·이어 묻기 53문제 | 50, 49 | 53, 53 |

  임베딩은 진짜 모델 대신 글자 조각을 비교하는 임시 방식을 썼습니다. 실제 회사 DB에서의 정답률은 아직 모릅니다. 원본의 벤치마크 점수는 영어 원본의 점수입니다.
- Docker 이미지는 GitHub에서 빌드되는 것까지만 확인했고, Docker Compose로 전체를 띄워 보지는 않았습니다. Helm 배포도 시험하지 않았습니다. Helm 차트에는 한국어 설정을 따로 넣지 않았습니다.
- 화면에 나오는 일부 오류 문구는 서버가 영어로 보내는 그대로 표시됩니다.

## 원본 업데이트 받기

화면 번역은 원본 소스를 고치지 않고 빌드할 때 입힙니다. 번역은 [frontend/i18n/ko.json](./frontend/i18n/ko.json) 한 파일에 있어서 원본 화면이 바뀌어도 충돌이 거의 없습니다.

```bash
git remote add upstream https://github.com/NVIDIA/auto-ontology.git
git fetch upstream && git merge upstream/main
cd frontend && pnpm install && pnpm i18n:check --unused --types
```

`i18n:check`는 원본에 새로 생겨 아직 번역이 없는 문구를 파일 위치와 함께 알려 줍니다. 번역이 없는 문구는 영어로 나올 뿐 빌드는 깨지지 않습니다.
엔진의 한국어 동작은 `AUTO_ONTOLOGY_LANGUAGE=ko`일 때만 켜지며, 대부분 이름에 `korean`이나 `language`가 들어간 파일에 있습니다.

## 이슈와 PR

버그 제보, 질문, 제안, PR 모두 환영합니다. 한국어와 영어 어느 쪽으로 써도 됩니다.

- **버그, 제안, 질문:** [이슈 올리기](https://github.com/yulmucoffee/auto-ontology/issues/new/choose). 틀린 답변을 제보할 때는 질문, 나온 SQL, 기대한 결과를 함께 적어 주세요.
- **PR:** 오타나 작은 버그는 이슈 없이 바로 보내도 됩니다. 큰 변경은 이슈에서 방향을 먼저 맞춰 주세요. 준비 방법은 [CONTRIBUTING.md](./CONTRIBUTING.md)에 있습니다.
- **화면 번역:** 어색한 문구는 [frontend/i18n/ko.json](./frontend/i18n/ko.json)만 고쳐서 보내면 됩니다.
- **보안 문제:** 공개 이슈로 올리지 말고 [SECURITY.md](./SECURITY.md)의 비공개 창구로 알려 주세요.

실제 회사 데이터, 개인정보, 비밀번호, API 키는 올리지 마세요. 이슈와 PR은 누구나 볼 수 있습니다.

들어온 이슈와 PR은 유지관리자의 AI 에이전트(Claude)가 검토하고, 유지관리자를 대신해 답변하거나 머지하거나 닫습니다. 보안, 라이선스, 새 의존성, CI, DB 스키마, 구조 변경, AI 에이전트 지침 파일은 유지관리자가 직접 결정합니다. 결정이 이해되지 않으면 그 글에 댓글을 남겨 주세요.

영어 원본에서도 똑같이 생기는 문제는 [원본 레포](https://github.com/NVIDIA/auto-ontology/issues)에도 알리면 원본에서 고쳐질 수 있습니다.

## 라이선스와 상표

원본과 같은 [Apache License 2.0](./LICENSE)을 따르며, 원본의 저작권 표시와 고지 파일을 그대로 두었습니다. 원본에서 바꾸거나 더한 파일은 [docs/korean-edition-changes.md](./docs/korean-edition-changes.md)에 있습니다.
Apache-2.0은 상표 사용권을 주지 않습니다. NVIDIA 이름과 로고는 NVIDIA의 상표이므로, 이 코드로 제품을 만들어 제공할 때는 화면의 로고와 이름을 자신의 것으로 바꾸세요.
