# 데스크톱 앱 설치와 운영

앱은 사용자가 로그인한 뒤 실행됩니다. 수동 CLI만 사용한다면 이 설치는 생략할 수 있습니다. 최초에는 [README](../README.md)의 수동 연결을 완료하고 전체 연결 상태를 확인합니다.

## 역할과 준비 사항

| 대상 | 준비 사항 |
|---|---|
| 컨트롤러 | Windows, Python 3.9 이상과 `pythonw.exe`, Orca CLI, Tailscale CLI, .NET Framework 4.x의 64비트 C# 컴파일러 |
| Windows 등록처 | Windows PowerShell 5.1, .NET Framework 4.x, Orca CLI |
| Mac 등록처 | Apple Silicon, macOS 13 이상, Python 3, Xcode Command Line Tools, Orca CLI |
| 일반 구성원 | Tailscale, Orca, 로컬 작업공간, Windows PowerShell 또는 macOS·Linux의 Python 3 |

처음 패키지를 만들 때 모든 구성원을 켜 두세요. 컨트롤러에 저장된 Orca 서버와 `members`가 정확하게 일치해야 합니다. 등록처로 명시한 PC만 상태 보고 앱을 받습니다.

## 1. 개인 패키지 만들기

컨트롤러에서 저장소 루트로 이동한 뒤 실행합니다. 아래 예시는 사용자 홈에 기본 설정과 기본 패키지 경로를 사용하는 경우입니다.

```powershell
python -B mesh.py --check-config
python -B mesh.py
python -B desktop/prepare.py --compile
```

`--compile`은 Windows 앱을 빌드하고 자체 검사를 수행합니다. 준비 명령은 앱을 다른 PC에 설치하지 않습니다. 생성된 **개인 패키지는 GitHub에 올리지 마세요.**

- 기본 출력은 `~/.orca-mesh/packages/build/<이름>`입니다. 다시 빌드하려면 비어 있는 새 경로를 지정합니다.
- 별도 경로를 사용할 때는 `python -B desktop/prepare.py --compile "<폴더>"`와 `python -B desktop/deliver.py --staging "<폴더>" inspect desk`처럼 두 명령에 같은 경로를 지정합니다.
- 컨트롤러 패키지는 원본 `mesh.conf` 위치를 기억합니다. 컨트롤러에서 해당 파일을 이동하거나 등록처와 포트를 변경하면 패키지를 다시 준비합니다.
- Windows 클라이언트는 자체 설치 경로에서 `desktop.conf`를 읽습니다. Mac 앱은 해당 Mac에서 빌드하고 로컬 서명합니다. 기존 `desktop.json`을 읽는 호환 코드도 포함합니다.

## 2. Windows 컨트롤러 시작

컨트롤러 패키지 안의 파일을 한 폴더에 함께 둡니다. 예를 들어 `self`가 `hub`이면 `build/hub`의 내용을 사용자 전용 `%LOCALAPPDATA%\OrcaMesh`로 복사합니다. 기존 설치가 있다면 먼저 설정과 실행 상태를 확인합니다. 앱이 사용 중인 폴더 위에 복사하지 마세요.

1. `OrcaMesh.exe`를 실행하고 알림 영역의 **Orca Mesh → Status / 상태**에서 오류가 없는지 확인합니다.
2. 로그인 때마다 실행하려면 Windows에서 `shell:startup`을 열고 해당 실행 파일의 바로가기를 추가합니다.
3. 신규 등록 전 다른 등록처에서 앱을 설치합니다. 배포 도중 점검이 겹치면 잠금이 해제된 뒤 다시 시도합니다.

## 3. 지정한 등록처에 배포

다음 명령은 컨트롤러에서 실행합니다. 이름은 실제 `registrars` 항목으로 바꾸세요. 매 단계마다 완료 여부를 확인합니다. 기존에 저장된 Orca 연결을 사용하며, 대상 PC에 임시 터미널이 열릴 수 있습니다.

**Windows 등록처 예시**

```powershell
python -B desktop/deliver.py inspect desk
python -B desktop/deliver.py install desk
python -B desktop/deliver.py login desk
python -B desktop/deliver.py start desk
python -B desktop/deliver.py check desk
```

`inspect`는 대상 계정, 기기 ID, 기존 설치 여부와 등록 목록을 점검합니다. `install`은 파일을 복사하고 확인합니다. `login`은 현재 사용자 시작 폴더에 바로가기를 만듭니다. `start`는 앱을 실행하고 작업용 셸이 종료된 뒤 앱이 계속 실행되는지 확인합니다. 기존 설치를 확인할 때는 `check`를 사용합니다.

**Mac 등록처 예시**

```powershell
python -B desktop/deliver.py inspect laptop
python -B desktop/deliver.py compile laptop
python -B desktop/deliver.py install laptop
python -B desktop/deliver.py check laptop
```

Mac은 `~/Applications/Orca Mesh.app`에 설치합니다. 최초 실행 시 로그인 항목 등록을 요청합니다. 승인이 필요하면 시스템 설정의 로그인 항목에서 본인이 설치한 앱을 확인하세요. Mac 메뉴 막대의 **Mesh → Start at login**에서도 확인할 수 있습니다.

기존 Mac 앱의 초기 빌드 전용 `upgrade`는 일반 설치 절차에 포함하지 않습니다. 이 명령은 호환되는 이전 버전을 백업하고 해당 메뉴 막대 앱을 정상 종료·교체·재실행하므로 소유자의 승인과 복구 계획이 있을 때만 사용하세요.

## 4. 사용 및 확인

새 PC에서 Tailscale과 Orca를 켜고 로컬 작업공간을 엽니다. 컨트롤러 또는 등록처 한 곳의 **원격 Orca 서버**에 새 PC를 한 번 등록합니다. 등록처는 약 30초마다 기기 ID의 해시 목록을 컨트롤러에 보냅니다. 컨트롤러가 다음 주기에 변경을 확인한 뒤 등록한 PC에서 실제 정보와 신원을 다시 대조합니다. 새 연결을 만들고 각 방향에서 실제 서버 ID를 확인합니다.

컨트롤러가 꺼져 있어도 기존 연결은 유지됩니다. 새 등록은 컨트롤러와 등록한 PC가 다시 통신할 수 있을 때 처리합니다. 미완료 방향을 저장하며 재시도 간격은 최대 10분입니다. 수동 삭제한 기존 연결은 자동 편입 기능이 상시 복구하지 않습니다.

| 표시 | 의미와 조치 |
|---|---|
| `Monitoring 3/3 \| 4 PCs` | 최근 105초 이내에 등록처 두 곳에서 보고가 들어왔고 컨트롤러도 정상입니다. 구성원은 4대입니다. 전체 접속 검증은 `python -B mesh.py`로 따로 실행합니다. |
| `Registration pending` 또는 `Registration needs review` | 이름 중복, 기기 교체, Tailscale 주소, 새 서버의 Orca 로컬 작업공간을 확인합니다. |
| `Waiting` | 아직 검증이 끝나지 않은 방향이 있습니다. 양쪽 PC의 연결 상태를 확인합니다. |
| `Waiting for controller` | 컨트롤러의 로그인 상태와 앱, Tailscale 연결을 확인합니다. |
| `Paused` | 현재 앱이 일시 중지됐습니다. 다시 시작하면 현재 목록을 확인합니다. |

## 통신, 중지, 권한 회수

- 컨트롤러는 Tailscale IPv4 주소의 `report_port`에서 등록처의 보고를 받습니다. 발신 IP와 등록처 지문을 대조합니다. 연결 작업에는 일회용 경로와 출발지 IP를 제한한 임시 포트를 사용합니다. 인터넷으로 포트를 공개하지 않습니다.
- Mac 앱에서 상태 보고용 HTTP 통신은 해당 컨트롤러의 Tailscale 주소에만 앱 단위로 허용합니다. macOS 전체 정책을 변경하지 않습니다.
- 페어링 링크는 설정에 저장하지 않습니다. Orca가 링크를 명령행 인자로 받는 동안 해당 기기의 권한 있는 프로세스에는 보일 수 있습니다. 실제 설정, 설치 패키지와 원본 진단 로그를 공유하지 마세요.
- 자동 편입 전체를 중지하려면 컨트롤러에서 **Pause** 또는 **Quit**을 선택합니다. 특정 등록처만 중지하려면 해당 PC에서 중지합니다. 로그인 시작도 해제하려면 Windows 시작 폴더에서 이 앱의 바로가기만 제거하거나 Mac의 로그인 항목을 끕니다.
- 감시를 중지하거나 명단에서 빼도 이미 부여한 권한은 유지됩니다. 접근을 회수하려면 해당 Orca 서버의 공유 화면에서 기기별 권한을 해제하고 다른 PC에 저장된 연결도 정리합니다.
