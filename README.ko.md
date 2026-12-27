# llm-wiki-raw-layer

Windows PC에 내 대화와 문서를 보관하고 한곳에서 검색하는 도구입니다. 커넥터 6개가
자료를 가져와 로컬 검색 색인을 만들고, 원하는 기록을 Markdown 위키의 원문으로
내보낼 수 있습니다.

[English](README.md)

![커넥터 6개가 가져온 기록을 로컬 원장에 추가하고 SQLite FTS5 색인을 갱신합니다. 색인에서 검색하거나 원하는 기록을 Markdown으로 내보낼 수 있습니다. 위키 정리를 실행하면 선택한 원문이 설정된 모델로 전송됩니다.](docs/overview.ko.svg)

- **수집**은 내 계정과 데스크톱 앱에서 가져온 기록을 커넥터별 원장에 차곡차곡 쌓습니다.
- **검색**은 전체 기록이나 앱 하나를 대상으로 합니다. 날짜, 채널, 대화방 등으로 범위를 좁힐 수 있습니다.
- **위키 만들기**는 원하는 기록을 Markdown으로 내보냅니다. 위키 정리를 실행하면 원문을 바탕으로 서로 연결된 페이지를 만듭니다.

## 동작 방식

| 커넥터 | 읽는 자료 |
|---|---|
| [Gmail](gmail/README.md) (`gmail`) | Google 앱 비밀번호로 IMAP을 통해 가져온 메일 |
| [Discord](discord/README.md) (`discord`) | Discord 데스크톱 앱 캐시에 남아 있는 메시지 |
| [Notion](notion/README.md) (`notion`) | Notion 데스크톱 앱 캐시에 남아 있는 페이지와 블록 |
| [Mattermost](mattermost/README.md) (`mattermost`) | 서버 REST API에서 내 계정으로 볼 수 있는 채널과 DM의 메시지 |
| [Claude Code](claudecode/README.md) (`claudecode`) | 로컬 대화 기록과 일부 도구 호출 요약 |
| [카카오톡](kakaotalk/README.md#scope-and-authorization) (`kakaotalk`) | 이 PC에서 내 계정으로 로그인한 카카오톡의 로컬 기록과 내 백업 |

`manage.py capture`는 기록을 앱별 원장에 추가한 뒤, 원장에 저장된 내용으로 SQLite
FTS5 검색 색인을 갱신합니다. 색인은 원장으로부터 다시 만들 수 있습니다.
Discord와 Notion은 데스크톱 앱의 캐시에 남아 있는 자료만 읽으며, 캐시에서 사라진
기록도 원장에는 남습니다.

### 데이터가 저장되고 전송되는 곳

![검색은 PC의 색인을 읽고 collect는 Markdown 원문을 PC에 저장합니다. 위키 정리는 원문을 선택한 모델 제공사로 보냅니다. images는 사진을 Claude로 보내고 다음 수집 때 돌려받은 글자를 색인에 추가합니다.](docs/data-flow.ko.svg)

보관 자료, 설정, 인증 정보는 저장소 밖의 데이터 폴더에 둡니다. 프로젝트를 Windows
사용자 폴더 아래에 설치하면 데이터 폴더는 `%USERPROFILE%\llm-wiki-data`입니다. 이
폴더는 공유하지 말고, 커넥터는 본인 계정과 PC에서만 사용하세요. 카카오톡 커넥터는
공식 API 없이 로컬 Windows 클라이언트를 사용하므로, 사용 전에 서비스 약관을 확인하세요.

`collect`는 로컬 위키 폴더에 Markdown 원문을 씁니다. 위키 정리를 실행하면 선택한
모델의 제공사로 원문이 전송되고, 요금제 사용량이나 API 비용이 발생할 수 있습니다.
내보내기 전에 범위를 확인하세요. 예를 들어 `kk_wiki_include`가 비어 있고 다른
필터를 지정하지 않으면 카카오톡 대화방 전체가 포함됩니다. `collect --prune`은 더
이상 내보내지 않는 원문 파일을 삭제합니다. Mattermost와 카카오톡의 선택 기능인
`images`는 설정에 지정한 채널이나 대화방의 사진을 Claude로 보내 사진 속 글자를
검색할 수 있게 합니다.

## 요구 사항

Windows, Python 3.12 이상, PowerShell 7.3 이상, Git for Windows가 필요합니다.
카카오톡 수집이나 전체 테스트를 실행할 Python에는 `pycryptodome`을 설치하세요.
커넥터별로 로컬 앱이나 계정 설정이 필요합니다. 에이전트 스킬은 Claude Code에
설치됩니다. 위키 정리를 사용하려면 [정리 엔진](llm.md#13-the-wiki-vault-headless-ingest)에도
접근할 수 있어야 합니다.

## 설치

GitHub에서 이 저장소에 접근할 수 있는 계정으로 Windows 사용자 폴더 아래에
클론하세요. 아래 명령은 `manage.py`가 있는 폴더에서 실행합니다.

```powershell
git clone https://github.com/getCurrentThread/llm-wiki-raw-layer "$env:USERPROFILE\llm-wiki-raw-layer"
Set-Location "$env:USERPROFILE\llm-wiki-raw-layer"
python -s -B tools/bootstrap.py doctor
```

실제 계정을 연결하기 전에 [운영 안내서](llm.md)를 읽으세요. 앱별 확인 절차, 계정
소유자가 직접 진행해야 하는 단계, 문제를 해결하는 방법이 나와 있습니다. 기본 앱
설정 파일은 `%USERPROFILE%\llm-wiki-data\raw` 아래의 앱별 폴더에 있는 `config.json`입니다.

### Mattermost 설정 예제

`https://mattermost.example.com`을 내 서버의 HTTPS 주소로 바꾸세요. 제외할 채널이
있으면 `mm_exclude_patterns`에 지정합니다. 예제에서는 빈 목록을 씁니다. 로그인은
내 터미널에서 진행하며 세션 토큰만 파일에 저장합니다. 토큰 파일은 공유하지 마세요.

```powershell
python -s -B manage.py setup mattermost
$config = Join-Path $env:USERPROFILE 'llm-wiki-data\raw\mattermost\config.json'
python -s -B tools/bootstrap.py config set mattermost mm_url 'https://mattermost.example.com'
python -s -B tools/bootstrap.py config set mattermost mm_exclude_patterns '[]'
python -s -B -m mattermost.fetch --login --config $config
python -s -B -m mattermost.fetch --auth-check --config $config
```

로그인 확인 결과가 `authenticated`이면 [Mattermost 설정 절차](llm.md#64-mattermost)에
따라 범위를 제한해 첫 기록을 받아옵니다. 자동 동기화를 켜는 단계에서 `mm_sync`를
설정하고 수집을 실행합니다. 처음 가져오는 기록이 많으면 여러 차례 실행해야 할 수
있습니다.

```powershell
python -s -B tools/bootstrap.py config set mattermost mm_sync true
python -s -B manage.py capture mattermost --config $config
python -s -B manage.py check mattermost --config $config
```

### 예약 수집과 에이전트 스킬

수동 수집과 확인을 마쳤다면 [운영 안내서](llm.md#5-generic-bring-up-steps)에 따라
Windows 예약 작업을 등록할 수 있습니다. 예약 수집에는 Git으로 받은 폴더가 필요합니다.
Claude Code에 전역 스킬을 설치하려면 먼저 `agents install --dry-run`으로 변경 내용을
확인하세요.

```powershell
python -s -B tools/bootstrap.py agents install --dry-run
python -s -B tools/bootstrap.py agents install
```

프로젝트 폴더를 옮기거나 이름을 바꿨다면 스킬을 다시 설치하고 수집 예약 작업을
다시 등록하세요. 둘 다 등록할 때의 경로를 기억합니다. 자세한 내용은
[에이전트 연동](llm.md#11-agent-integration-claude-code)을 참고하세요.

## 사용법

### 보관한 기록 검색하기

`search all`은 전체 앱을, `search <app>`은 앱 하나를 검색합니다. `--format skim`은
검색어 주변을 짧게 잘라 번호를 붙여 보여 줍니다. 본문 전체를 읽으려면 검색어, 필터,
정렬, 건수를 그대로 두고 `--pick`으로 번호를 골라 `--max-text 0`을 붙이세요. 수집 후
번호가 달라질 수 있으니 출처와 날짜를 확인하세요. 결정, 일정, 이후 정정 사항을 확인할
때는 본문과 주변 대화를 함께 읽으세요.

![가상의 회의 공지에서 1번은 14:00에 시작한다고 알리고, 3번은 변경된 시각이 잘려 보입니다. --pick 1,3 --max-text 0으로 두 메시지의 원문을 읽으면 변경된 시작 시각이 16:00임을 확인할 수 있습니다.](docs/search-example.ko.svg)

```powershell
python -s -B manage.py search all "회의 OR 일정" --limit 5 --format skim
python -s -B manage.py search all "회의 OR 일정" --limit 5 --pick 1,3 --max-text 0
python -s -B manage.py search all "회의 OR 일정" --since 7d --sort newest --format lines
python -s -B manage.py search mattermost "공지" --in "자료공유" --format lines
python -s -B manage.py search kakaotalk --in "방 이름" --sort newest --format lines
python -s -B manage.py search --help
```

### 위키로 내보내고 열기

Obsidian에서 열 수 있는 위키 템플릿 두 가지를 제공합니다. `second-brain`은 일반
노트용, `dev-brain`은 개발 기록용입니다. [위키 설정 안내](llm.md#13-the-wiki-vault-headless-ingest)에
따라 위키 폴더를 만들고 앱별 내보내기 범위와 정리 엔진을 설정하세요. 첫 번째 명령은
저장하기 전에 내보낼 파일 수를 보여 줍니다. 위키가 만들어지면 `search wiki`로 페이지를
검색하고 `view`로 브라우저에서 열 수 있습니다.

```powershell
python -s -B manage.py collect mattermost --dry-run
python -s -B manage.py search wiki "회의 OR 일정" --vault second-brain --format lines
python -s -B manage.py view
```

![가상 자료로 그린 뷰어 화면입니다. 메시지에서 회의 공지 두 건을 찾고, 그래프에서 회의록과 연결된 페이지를 살펴보고, 진행 화면에서 원문 처리 건수와 다음 실행의 예상 비용을 확인합니다.](docs/viewer.ko.svg)

뷰어에서는 위키 페이지를 읽고 고치거나 페이지 간 연결을 그래프로 볼 수 있습니다.
수집한 기록도 검색할 수 있습니다. 설정 화면에서 커넥터 설정, 첫 수집, 예약 작업, 위키
생성을 진행할 수 있습니다. 진행 화면에서는 위키 정리 상태와 예상 비용을 확인한 뒤
정리를 시작할 수 있습니다. 서버는 `127.0.0.1`에서만 열립니다. 주소에는 접근 키가
들어 있으므로 공유하지 마세요. Ctrl+C로 종료합니다.

`python -s -B tools/build_exe.py`를 실행하면 `manage.py` 옆에 `llm-wiki.exe`와
`llm-wiki.lnk`가 만들어집니다. 데스크톱 뷰어는 위키 폴더가 없어도 열립니다. 끝내려면
시계 옆 아이콘 메뉴에서 **종료**를 고르세요. 실행 파일은 프로젝트 폴더에 두고,
스마트 앱 컨트롤이 막으면 바로 가기를 사용하세요. Python이 없는 PC로 가져가려면
`--pack`에 새 폴더나 빈 폴더를 지정해 빌드한 뒤 만들어진 폴더를 통째로 옮기세요.

### 메시지 보내기

전송과 관리는 수집과 별도 명령으로 실행합니다. 승인한 작업에만 사용하세요. Mattermost는
글, 답글, 채널 관리를 지원합니다. 보낼 글을 UTF-8 파일에 저장한 뒤 `--dry-run`으로
먼저 확인하세요. 채널 ID는 `search mattermost --list --in "자료공유" --fields all`의
`channel_id`입니다.

```powershell
python -s -B -m mattermost.admin post --channel-id '<채널 ID>' --message-file message.txt --dry-run
```

예제의 자리표시자를 채널 ID로 바꾸세요. 확인한 글을 보내려면 `--dry-run`을 빼고 다시
실행합니다. 전송 전에 최근 글 60개에서 같은 내용이 있는지 확인하며 첨부 없는 텍스트를
지원합니다. 채널 일괄 작업 계획과 확인 절차는
[Mattermost 관리 안내](mattermost/README.md#administration-adminpy)를 참고하세요.

카카오톡은 로그인된 본인의 클라이언트에서 UTF-8 200바이트 이내의 일반 텍스트를 한
번에 한 건 보낼 수 있습니다. 지원하는 클라이언트 버전은 `26.9.1.5339`입니다. 결과가
`sent`이면 전송이 확인된 것입니다. `unconfirmed`나 `failed_after_write`도 이미
전송됐을 수 있으니 다시 보내기 전에 대화방을 확인하세요.

### 모델 사용량

`python -s -B -m tools.token_usage`는 위키 정리, 월간 요약, 아침 브리핑, 일정 갱신의
보관된 실행 기록을 읽습니다. `measured_tokens`는 새 입력, 캐시 읽기와 쓰기, 출력의
합계입니다. `unknown_records`는 사용량을 알 수 없어 합계에서 빠진 기록 수입니다.
대화형 채팅과 삭제된 로그는 집계에서 제외됩니다.

Claude Code로 위키를 정리할 때 지원하는 원문은 초안의 내용을 인용한 원문 행과
대조한 뒤 게시합니다. 기본으로 한 묶음이나 분할 원문 한 부분을 처리하며, 검증형
초안은 최대 3회 모델을 호출합니다. `--no-verified-draft`를 지정하면 1회 호출하는
편집기를 사용합니다. 지원하는 원문, 파일명 요약, 호출 한도, 재시도는
[위키 정리 실행 안내](tools/agent_templates/skills/llm-wiki-ingest/SKILL.md#the-runner-scriptsingest_runnerpy)를
참고하세요. `python -s -B tools/benchmark_ingest.py --live long editor`로 임시
위키의 합성 자료를 편집기에 넣어 시험할 수 있습니다. Claude 사용량이 발생합니다.
다른 시나리오는 `prose`와 `complex`이며, 검증형 초안을 시험하려면 `editor` 대신
`draft`를 지정하세요.

## 테스트

```powershell
python -s -m pip install pycryptodome
python -s -B manage.py test
python -s -B manage.py check
```

테스트는 임시 폴더에 합성 데이터를 만들어 실행합니다. 저장소 점검은 커넥터가 공통
규약을 따르는지, 데이터 파일이나 실제 설정 값이 Git에 들어갔는지 확인합니다.
명령 목록은 `python -s -B manage.py --help`, 개별 명령의 사용법은
`python -s -B manage.py help <command>`에서 확인할 수 있습니다.

## 저장소 구조

| 경로 | 내용 |
|---|---|
| [manage.py](manage.py) | 명령 진입점 |
| [rawlayer/](rawlayer/)와 [appkit/](appkit/) | 원장, 색인, 검색, 커넥터 공통 코드 |
| [config/apps.py](config/apps.py) | 커넥터 등록, 예약 일정, 위키 내보내기 형식 |
| [wikiview/](wikiview/) | 브라우저 및 데스크톱 뷰어 |
| [tools/](tools/) | 초기 설정 도구, 데스크톱 실행 파일 빌더, 에이전트 스킬 템플릿 |
| [llm.md](llm.md) | 실제 계정 연결, 상태 점검, 복구 안내 |

## 출처

Mattermost 수집기는 저장소 이력에 보존된 mattertok 0.1.0을 옮겨 만든 것입니다.
Discord 아카이브는 DiscordChatExporter의 JSON 형식을 따르며, 캐시를 읽는 방식은
MIT 라이선스의 discrawl Discord 데스크톱 스캐너를 참고했습니다.
[Mattermost 문서](mattermost/README.md#collection-and-authentication)와
[Discord 문서](discord/README.md)를 참고하세요.
[위키 정리 스킬](tools/agent_templates/skills/llm-wiki-ingest/SKILL.md)은 LLM Wiki
패턴 문서와 llm_wiki v0.6.13의 정리 규칙을 바탕으로 합니다.
