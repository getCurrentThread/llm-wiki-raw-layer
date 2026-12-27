# llm-wiki-raw-layer

카카오톡과 Mattermost 메시지를 내 PC에 모아 검색하고, 내 계정으로 메시지를 보내는 Windows용 Python 도구입니다.
gmail, discord, notion, claudecode(Claude Code 대화 기록)도 같은 방식으로 수집합니다.

수집한 내용은 지우거나 고치지 않는 원장(ledger)에 쌓이고, SQLite FTS5 색인으로 검색합니다. LLM 위키를 만들 때 원본 자료로
쓰려고 만들었습니다.

| | 읽기(수집과 검색) | 쓰기(전송) |
|---|---|---|
| Mattermost | REST API v4로 내가 들어가 있는 채널과 DM | 채널·DM에 글과 답글, 채널·멤버·웹훅 만들기 |
| 카카오톡 | 이 PC에 로그인된 PC 카톡의 로컬 DB | 내 계정으로 한 번에 한 건, UTF-8 200바이트까지의 일반 텍스트 |

## 쓰기 전에 알아 둘 점

- **본인 계정과 본인 PC에서만 씁니다.** 다른 사람의 데이터를 읽는 도구가 아닙니다.
- 카카오톡 기능은 공식 API가 아닙니다. 읽기는 로컬 DB를 복호화하고, 쓰기는 실행 중인 클라이언트를 frida로 호출합니다.
  서비스 약관과 계정 제한 위험은 사용자가 판단해야 합니다.
- 카카오톡 전송은 `kakaotalk/admin.py`의 `VERSION_SPECS`에 있는 클라이언트 버전에서만 동작합니다. 지금은
  `26.9.1.5339` 하나이고, 다른 버전이면 `version_mismatch`로 거부합니다.
- 수집한 대화, 설정, 토큰, 키는 저장소 밖 `%USERPROFILE%\llm-wiki-data`에만 저장됩니다. 이 폴더는 공유하지 마세요.

## 준비

- Windows, Python 3.12 이상, PowerShell 7.3 이상, Git for Windows
- 카카오톡 읽기와 전체 테스트: `pip install pycryptodome`
- 카카오톡 쓰기: `pip install frida`

프로젝트 폴더는 사용자 폴더(`%USERPROFILE%`) 아래에 두고, 모든 명령은 그 폴더에서 실행합니다. 폴더 이름은
자유입니다. 스킬을 설치한 뒤 이름이나 위치를 바꿨다면 새 폴더에서 `python -s -B tools/bootstrap.py agents install`을
다시 실행하고, 예약 작업도 다시 등록하세요. 둘 다 설치하거나 등록할 때의 경로를 씁니다. 받은 상태를 먼저 확인합니다.

```powershell
python -s -B manage.py test
python -s -B manage.py check
```

아래 명령의 `<CFG>`는 `%USERPROFILE%\llm-wiki-data\raw\<앱>\config.json`의 전체 경로입니다.

## Mattermost 읽기

1. `python -s -B manage.py setup mattermost`로 데이터 폴더와 `config.json`을 만듭니다.
2. `config.json`의 `mm_url`에 서버의 `https://` 주소를 적습니다. `mm_exclude_patterns`에는 수집하지 않을 채널 이름의 일부를 적고, 없으면 `[]`로
   둡니다.
3. `python -s -B -m mattermost.fetch --login --config <CFG>`로 로그인합니다. 비밀번호는 저장하지 않고 세션 토큰만 남깁니다.
4. `config.json`의 `mm_sync`를 `true`로 바꿉니다.
5. `python -s -B manage.py capture mattermost --config <CFG>`로 수집합니다. 처음에는 전체 기록을 받으므로 여러 번 실행해야 할
   수 있습니다.

## 카카오톡 읽기

1. PC 카톡에 로그인해 둡니다.
2. `python -s -B manage.py setup kakaotalk`로 데이터 폴더와 `config.json`을 만듭니다.
3. `python -s -B manage.py setup kakaotalk --provision --scan --restart-client`로 복호화 키를 찾습니다. 카톡이 재시작되고 최대
   20분쯤 걸립니다.
4. `python -s -B manage.py capture kakaotalk --config <CFG>`로 수집합니다.

## 검색

일정·결정·정정 사항을 확인할 때는 `--max-text 0`으로 본문을 읽습니다. 결과가 잘렸으면 기간을 좁히거나
`--limit`을 늘리세요. `--format skim`은 시각과 출처, 검색어 주변을 빠르게 훑는 용도입니다.
뒷부분의 취소나 변경이 보이지 않을 수 있습니다. `--pick`은 같은 조건과 순서, 건수로 다시 검색한 결과에서
번호를 선택합니다. 색인이 바뀌면 번호가 달라질 수 있으니 시각과 출처, 내용을 다시 확인하세요.

```powershell
python -s -B manage.py search all "회의 OR 일정" --limit 5 --format skim
python -s -B manage.py search all "회의 OR 일정" --limit 5 --pick 1,3 --max-text 0
python -s -B manage.py search all "회의 OR 일정" --since 7d --sort newest --format lines
python -s -B manage.py search mattermost "공지" --in "자료공유" --format lines
python -s -B manage.py search kakaotalk --in "방 이름" --sort newest --format lines
python -s -B manage.py search --help
```

## 위키 보기

```powershell
python -s -B manage.py view
```

데이터 폴더에 있는 위키(`second-brain`, `dev-brain`)를 브라우저에서 읽고, 검색하고, 고칩니다. 페이지 사이의 연결은 그래프로, 위키
정리의 진행 상황은 표로 보여 줍니다. 수집한 메시지도 앱, 보낸 사람, 날짜를 골라 찾을 수 있고, 위키 정리는 진행 화면에서 예상 비용을 확인한 뒤
바로 시작할 수 있습니다. 설정 화면에서는 앱 설정, 첫 수집, 예약 등록, 위키 준비를 버튼으로 하나씩 진행합니다. 이 PC에서만
열리며 Ctrl+C로 끝냅니다. 출력되는 주소에는 키가 들어 있으니 공유하지 마세요. 위키 폴더가 아직 없으면 실행되지 않지만, 아래의 실행 파일은 그때도 열립니다.

터미널 없이 열려면 실행 파일을 한 번 만들어 둡니다.

```powershell
python -s -B tools/build_exe.py
```

프로젝트 폴더에 생긴 `llm-wiki.exe`를 더블 클릭하면 위키가 창으로 열리고 시계 옆에 아이콘이 남습니다. 창을 닫아도 끝나지
않습니다. 아이콘을 누르거나 `llm-wiki.exe`를 다시 실행하면 창이 다시 열리고, 아이콘을 오른쪽 클릭해 **종료**를 고르면 끝납니다.

- 실행 파일만 다른 곳으로 옮기면 열리지 않습니다. 바탕 화면에는 바로 가기를 만드세요.
- Windows의 스마트 앱 컨트롤이 실행을 막으면 같은 폴더의 `llm-wiki.lnk`로 엽니다.
- Python이 없는 PC에서도 쓰려면 `python -s -B tools/build_exe.py --pack <새 폴더>`로 만든 폴더를 USB 등으로 통째로 옮깁니다. 웹이나
  메일로 받은 파일은 Windows가 "인식할 수 없는 앱"으로 막습니다.

## Mattermost 쓰기

보낼 글을 UTF-8 파일로 저장하고, `--dry-run`으로 확인한 다음 보냅니다. 채널 id는
`search mattermost --list --in "채널 이름" --fields all`의 `channel_id`입니다.

```powershell
python -s -B -m mattermost.admin post --channel-id <채널 id> --message-file message.txt --dry-run
python -s -B -m mattermost.admin post --channel-id <채널 id> --message-file message.txt
```

최근 글 60개 안에 같은 내용이 있으면 다시 보내지 않습니다. 파일 첨부는 지원하지 않습니다. 채널을 한꺼번에 만드는 `plan`, `apply`,
`verify`는 `mattermost/admin.py`의 docstring에 있습니다.

## 카카오톡 쓰기

`<TPL>`은 `%USERPROFILE%\llm-wiki-data` 안의 전체 경로입니다(예: `...\raw\kakaotalk\admin\template.json`).

1. `python -s -B -m kakaotalk.admin calibrate --template <TPL>`을 실행하고, 3분 안에 PC 카톡에서 일반 텍스트를 한 번 직접
   보냅니다. 처음 한 번만 합니다.
2. `python -s -B -m kakaotalk.admin check --template <TPL>`로 상태를 확인합니다.
3. 아래 명령을 `--dry-run`으로 먼저 실행하고, 이상이 없으면 `--dry-run`을 빼고 보냅니다.

```powershell
python -s -B -m kakaotalk.admin send --template <TPL> --room "방 이름" --message-file message.txt --dry-run
```

`sent`만 전송 성공입니다. `unconfirmed`와 `failed_after_write`는 이미 갔을 수 있으므로, 다시 보내기 전에 방을 확인하세요.

## 구조

| 위치 | 내용 |
|---|---|
| `manage.py` | 모든 명령의 시작점: `setup`, `capture`, `search`, `check`, `schedule`, `collect`, `images`, `view`, `app`, `test` |
| `rawlayer/` | 앱 공통 코어: 원장, 색인, 검색 |
| `appkit/` | 앱들이 함께 쓰는 보조 코드 |
| `mattermost/`, `kakaotalk/` 등 | 앱별 수집(`fetch.py`, `origins.py`), 검색(`search.py`), 전송(`admin.py`) |
| `wikiview/` | 위키를 읽고 고치는 뷰어(`manage.py view`, 창으로 여는 `manage.py app`) |
| `tools/` | 점검 도구 `bootstrap.py`, `llm-wiki.exe`를 만드는 `build_exe.py`, Claude Code 스킬 템플릿 |
| `llm.md` | AI 에이전트에게 설치를 맡길 때 읽히는 운영 안내서(영문) |

예약 수집(`manage.py schedule`)은 git으로 받은 폴더가 필요합니다. 압축 파일로 받았다면 수동 수집까지만 사용하세요.
