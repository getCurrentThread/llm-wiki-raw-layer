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

## 모델 사용량

`python -s -B -m tools.token_usage`로 위키 정리, 월간 요약, 아침 브리핑과 일정 갱신의 보관된 실행 기록을
집계합니다. `measured_tokens`는 매 턴의 새 입력, 캐시 읽기와 쓰기, 출력을 더한 값입니다.
`unknown_records`는 사용량을 알 수 없어 합계에서 빠진 기록 수입니다. 대화형 채팅과 삭제된 로그는 제외됩니다.

Claude Code를 사용하는 위키 정리는 기본 양식의 새 원문과 지원하는 기존 양식의 Mattermost·카카오톡
월별 원문에 검증형 초안을 기본으로 사용합니다. `--no-verified-draft`로 편집기를 직접 사용할 수 있습니다.
`--limit`을 생략하면 한 묶음 또는 분할 원문 한 부분만 처리합니다. 검증형 초안은 2~3회, 편집기는 1회 호출합니다.
검증 모델은 각 문장의 원문 행을 지정하고 누락을 보완합니다.
프로그램은 인용한 행의 숫자와 주요 단위, 본문의 행사 시각을 대조하고 관련 문서를 양방향으로 연결합니다.
Mattermost와 카카오톡 메시지에 지원하는 파일 확장자가 있으면 한 줄 요약 아래에 날짜, 파일명에서
확인한 주제, 형식과 등장 횟수, 원문 행 번호를 표로 표시합니다. 같은 날짜에 파일명 표기와 형식이 모두 같은 경우에만
연속된 항목을 묶습니다. 파일명에서 빠진 단어는 검증 단계에서 복원하거나 개인정보, 무의미한 식별자,
중복 날짜, 주변 문장 중 하나로 제외 사유를 밝혀야 합니다. 완전히 가린 파일명은 ‘파일명 가림’으로
표시하고 결정·마감 등 대화 내용은 표 아래에 남깁니다. 횟수는 고유 파일 수나 전송 성공 여부를 뜻하지 않습니다.
검증에 실패한 문서만 한 차례 다시 검증합니다. 모델이 거절하거나 최종 검사에 실패하면 묶음을
게시하지 않고 실패 단계를 기록합니다. 같은 실행에서 편집기를 다시 호출하지 않습니다. 다음 검증형
실행은 해당 원문들을 개별 처리합니다. 원문이 바뀌면 이전 실패 기록을 초기화합니다.
검증 결과가 의미상 정확성이나 완전성까지 보증하지는 않습니다. 호출이 3회 미만 남거나
분할 처리 중이면 처음부터 편집기를 사용합니다. 검증 재시도에 필요한 호출이 실행 도중 부족해지면
다음 실행까지 보류합니다.

실제 모델 비교는 `python -s -B tools/benchmark_ingest.py --live long editor`로 실행합니다.
`long`은 긴 점검 일지, `prose`는 서술형 보고서, `complex`는 회의록과 기존 문서 연결입니다. 같은 조건에서 마지막 인자를
`draft`로 바꾸면 검증 경로를 요청합니다. `verified`가 참인 경우에만 검증한 초안이 저장됐습니다.
임시 위키에 합성 자료만 쓰며 Claude 사용량이 발생합니다.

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
