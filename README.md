# 보안 노트패드 (personal-notepad)

DB·서버 접속 정보를 평문 txt 대신 **암호화된 볼트**에 보관하고, 마스터 비밀번호를 아는 본인만 열어 편집·복사·붙여넣기 할 수 있는 Notepad++ 스타일 편집기입니다.

- 설치된 Python으로 스크립트를 직접 실행합니다 (exe 없음 → 서명 없는 실행 파일 차단 문제 회피)
- 노트는 AES-256-GCM으로 암호화되고, 키는 마스터 비밀번호에서 scrypt로 유도합니다
- 10분 동안 입력이 없으면 자동 잠금, 복사한 내용은 30초 뒤 클립보드에서 삭제, Windows 클립보드 기록(Win+V)·클라우드 동기화 제외

## 1. 준비

1. Python 3.10 이상 (python.org 설치본, 설치 시 tcl/tk 포함 기본값 유지)
2. `cryptography` 패키지 하나만 필요합니다.

```bat
python -m pip install --user cryptography
```

### pip이 막혀 있을 때 (wheel 파일 반입)

인터넷이 되는 PC에서 회사 PC와 **같은 Python 버전**으로 받아 옵니다.

```bat
python -m pip download cryptography --only-binary=:all: --platform win_amd64 --python-version 3.12 -d wheels
```

`wheels` 폴더(cryptography와 cffi, pycparser 파일)를 회사 PC로 옮긴 뒤:

```bat
python -m pip install --user --no-index --find-links wheels cryptography
```

## 2. 실행

```bat
pythonw notepad.pyw
```

바탕화면 바로 가기를 만들 때는 대상에 `pythonw.exe "D:\personal_notepad\notepad.pyw"`를 넣습니다.
볼트는 기본으로 프로그램 옆 `vault` 폴더에 만들어집니다. 다른 위치를 쓰려면 `--vault 경로`를 붙입니다.

처음 실행하면 마스터 비밀번호(10자 이상)를 두 번 입력해 볼트를 만듭니다.

| 단축키 | 기능 |
|--------|------|
| Ctrl+N | 새 노트 |
| Ctrl+S | 저장 (암호화) |
| F2 | 제목 변경 |
| Ctrl+W | 탭 닫기 |
| Ctrl+F | 찾기 |
| Ctrl+L | 즉시 잠금 |
| 탭 이름 옆 x → 삭제 / 닫기만 / 취소 | 노트 삭제 또는 탭 닫기 |
| 노트 목록에서 오른쪽 클릭 → 삭제 (또는 목록 선택 후 Delete) | 노트 삭제 |

설정 메뉴에서 자동 잠금 시간(1~120분), 클립보드 삭제 시간(5~600초), 마스터 비밀번호를 바꿀 수 있습니다.

## 3. 백업

`vault` 폴더를 통째로 복사하면 됩니다. 파일은 모두 암호문이고 파일 이름도 무작위라 제목이 드러나지 않습니다.
백업을 복원할 때는 **백업 당시의 마스터 비밀번호**가 필요합니다.

## 4. 꼭 알아 둘 점 (알려진 한계)

- **마스터 비밀번호를 잊으면 복구할 방법이 없습니다.** 복구 수단은 곧 뒷문이기 때문에 의도적으로 만들지 않았습니다.
- 잠금 해제 중에는 노트 내용이 프로그램 메모리에 있습니다. Python 특성상 메모리에서 비밀번호·내용을 확실히 지울 수 없으므로, 메모리 덤프 공격은 막지 못합니다.
- 키로거·화면 녹화 등 PC 자체가 감염된 상황은 막지 못합니다.
- 같은 볼트는 한 창에서만 열 수 있습니다. 두 번째 실행은 "이미 다른 창에서 열려 있습니다"로 거부됩니다 (볼트 폴더 옆 `vault.lock` 파일 사용).
- 누군가 `.snote` 파일을 **같은 노트의 예전 백업본으로 바꿔 넣거나 노트 파일을 지우면** 탐지하지 못합니다 (내용 변조·다른 노트와의 교체는 탐지합니다).
- 프로그램이 강제 종료되면 클립보드 자동 삭제가 실행되지 않습니다.
- `vault.json`이 없어지면 노트를 열 수 없습니다. 이 경우 새 볼트를 만들지 않고 복원 안내만 표시하므로 백업에서 `vault.json`을 복원하세요.
- 회사 보안 정책상 이 방식이 허용되는지는 보안 담당자에게 확인하세요.

## 5. 개발

```bash
python -m pip install -r requirements.txt -r requirements-dev.txt
python -m pytest                   # 볼트·로직 테스트 (화면 테스트는 DISPLAY 없으면 건너뜀)
xvfb-run -a python -m pytest       # 리눅스에서 화면 테스트까지
```

스펙과 완료 기준은 `.claude/harness/spec.md`, `.claude/harness/plan.md`에 있습니다.
