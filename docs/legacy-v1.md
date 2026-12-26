# Mesh Lab v1 · 중앙 컨트롤러

> 이 문서는 기존 v1 설치를 위한 보관본입니다. 새 환경은 [분산형 v2 안내](../README.md)를 따르세요. 두 엔진을 동시에 실행하지 마세요.

Orca 서버를 한 번 등록하면 지정한 PC들이 서로 원격 작업을 할 수 있도록 **누락된 방향의 연결만 추가**하는 도구입니다. Windows 컨트롤러와 Windows·macOS 등록용 앱, 수동 점검 CLI가 들어 있습니다.

> [!IMPORTANT]
> 자동 편입을 켜면 등록처에서 추가한 새 서버에 기존 PC들의 원격 터미널 접근 권한이 생깁니다. 모든 구성원이 서로를 신뢰할 수 있는 환경에서만 사용하세요. Tailscale에 기기가 보인다는 이유만으로 편입하지는 않습니다.

## 동작 방식

- **컨트롤러**는 등록 내역을 확인하고, 새 연결을 만들고, 양쪽의 서버 ID를 검증합니다.
- **등록처**는 새 서버를 추가할 권한이 있는 PC입니다. 컨트롤러 자신과 `registrars`에 지정한 PC만 해당합니다.
- **일반 구성원**은 메쉬에 참여합니다. 새로 들어온 PC는 자동으로 등록 권한을 받지 않습니다.

메쉬에 PC가 `N`대 있으면 전체 접속 방향은 `N × (N − 1)`개입니다. 예를 들어 3대에서 4대로 늘면 6개에서 12개가 됩니다.

### 메인 PC와 새 원격 PC 중 어디서 시작하나요?

**메인 PC와 새 원격 PC 어느 쪽에서든 연결 절차를 시작할 수 있습니다.** 자동 편입의 트리거는 메인 PC나 지정된 등록처의 Orca 서버 목록에 새 설치 ID가 나타나는 것입니다. 아래에서는 메인 PC를 `hub`, 기존 등록처를 `desk`, 새 원격 PC를 `studio`라고 부릅니다.

- **메인 PC에서 시작**할 때는 `hub`의 **설정 → 원격 Orca 서버 → 서버 추가**에서 `studio`를 등록합니다.
- **새 원격 PC에서 시작**할 때는 `studio`에서 페어링 링크를 발급하고, 그 링크로 `hub` 또는 `desk`에 `studio`를 등록합니다. 페어링 링크는 공유 문서나 로그에 남기지 마세요.

`A → B`는 A에서 B로 원격 작업할 수 있다는 뜻입니다. **`studio → hub`만 먼저 등록하면** 새 PC에서 메인 PC로 접속할 수 있지만, 기존 등록처의 목록은 바뀌지 않습니다. 이때도 `hub` 또는 `desk`에 `studio`를 한 번 등록해야 자동 편입이 시작됩니다.

```mermaid
flowchart TD
    Main["메인 PC hub에서 시작"] --> Add["Orca에서 서버 추가 선택"]
    New["새 원격 PC studio에서 시작"] --> Link["studio에서 페어링 링크 발급"]
    Add -->|"studio의 링크 입력"| Save["hub에 studio 등록"]
    Link -->|"hub에서 사용"| Save
    Link -->|"desk에서 사용"| Peer["desk에 studio 등록"]
    Save -->|"직접 조회"| Check["hub가 mesh.conf와 대조"]
    Peer -->|"설치 ID 해시 보고"| Check
    Check -->|"기존 ID"| Skip["중복 가입 생략"]
    Check -->|"새 ID"| Verify["등록 원본과 기기 신원 검증"]
    Verify -->|"실패"| Wait["5분 뒤 가입 재확인"]
    Verify -->|"통과"| Forward["hub → studio 연결 확인"]
    Forward --> Store["명단과 남은 연결 방향 저장"]
    Store --> Reverse["studio → hub 역방향 확인 및 연결"]
    Store --> Others["studio ↔ 나머지 PC 양방향 확인 및 연결"]
```

`hub`는 약 30초마다 자신의 서버 목록과 등록처의 보고를 확인합니다. `desk`도 약 30초마다 설치 ID 해시 목록을 보내므로 두 주기가 엇갈리면 감지에 약 1분이 걸릴 수 있습니다. `hub`는 보고를 받은 뒤 `desk`의 실제 등록 내역을 다시 읽고 Orca 설치 ID와 Tailscale 기기 ID를 확인합니다.

### 등록처에서 시작한 연결이 양방향이 되는 과정

**편입이 끝나면 `hub ↔ studio`도 양방향입니다.** 아래 예시에서 점선은 감지와 확인을 위한 메시지이고 실선은 Orca 원격 접속 방향입니다. 실제 처리 순서는 PC의 접속 상태에 따라 달라집니다.

```mermaid
sequenceDiagram
    participant D as 등록처 desk
    participant H as 메인 PC hub
    participant S as 새 PC studio
    participant P as 나머지 5대
    D->>S: 사용자가 한 번 등록
    D-->>H: 설치 ID 해시 목록 보고
    H-->>D: 원래 등록 내역 조회
    D-->>H: 등록 정보 반환
    Note over H,S: 기기 신원과 주소 확인
    H->>S: hub → studio 연결 확보
    Note over H: 명단과 대기 목록 저장
    S->>H: studio → hub 역방향 확인 및 연결
    S->>D: desk로 역방향 확인 및 연결
    loop 나머지 PC마다
        P->>S: 새 PC로 연결
        S->>P: 기존 PC로 연결
    end
    Note over D,P: 방향별로 실제 접속과 서버 ID 검증
```

기존 7대에 1대를 추가하면 새 PC와 주고받는 방향은 **14개**입니다. `desk → studio`를 직접 등록했다면 자동으로 추가할 방향은 최대 13개입니다. 이미 연결된 방향은 다시 만들지 않습니다.

### 오프라인과 재시도

가입 검증에 실패하면 같은 등록처에서 발견한 같은 후보를 5분 뒤 다시 확인합니다. 가입에 성공하면 `mesh.conf`에 구성원을 저장하고, `pending.json`에 새 PC와 관련된 미완료 방향을 기록합니다.

```mermaid
flowchart TD
    Queue["pending.json에서 미완료 방향 읽기"] --> Ready["출발 PC와 도착 PC 상태 확인"]
    Ready -->|"둘 다 온라인"| Check["기존 연결과 서버 ID 확인"]
    Ready -->|"오프라인"| Keep["대기 목록에 유지"]
    Check -->|"이미 정상"| Done["완료한 방향을 목록에서 제거"]
    Check -->|"미연결"| Connect["연결 추가 후 접속 검증"]
    Check -->|"충돌 또는 접속 실패"| Keep
    Connect -->|"성공"| Done
    Connect -->|"실패"| Keep
    Keep --> Retry["30초부터 최대 10분까지 간격을 늘려 재시도"]
    Retry -.-> Queue
```

`hub`가 꺼져도 기존 페어링은 유지됩니다. 컨트롤러를 다시 실행하면 저장된 대기 목록을 읽어 이어서 처리합니다. 기존 PC끼리 사용자가 삭제한 연결은 자동 편입 대상에서 제외됩니다.

## 시작하기

1. 각 PC에 Orca와 Tailscale을 설치하고 로그인합니다. Orca 터미널에서 `orca`를 실행할 수 있어야 합니다. 각 PC에 로컬 작업공간을 최소 하나 열어 둡니다.
2. Windows 컨트롤러에서 다른 초기 PC를 각각 한 번씩 Orca의 **설정 → 원격 Orca 서버 → 서버 추가**에 등록합니다. Tailscale IPv4 주소를 사용합니다. 이름은 짧은 영문 소문자, 숫자, 하이픈, 밑줄로 정합니다.
3. 컨트롤러에서 Python 3.9 이상과 `tailscale` CLI가 실행되는지 확인합니다. 저장소 루트의 PowerShell에서 다음 명령으로 개인 설정을 만듭니다. 기존 설정이 있는 경우 [설정 이전](configuration.md#기존-설정-이전)을 먼저 확인하세요.

```powershell
$folder = Join-Path $HOME ".orca-mesh"
$conf = Join-Path $folder "mesh.conf"
if (!(Test-Path -LiteralPath $folder)) {
    New-Item -ItemType Directory -Path $folder | Out-Null
}
if (!(Test-Path -LiteralPath $conf)) {
    Copy-Item -LiteralPath ".\mesh.conf.example" -Destination $conf
}
```

4. `mesh.conf`를 UTF-8 JSON으로 편집합니다. [예시 파일](../mesh.conf.example)의 `hub`는 컨트롤러 이름, `desk`와 `laptop`은 실제 Orca에 저장한 이름으로 바꿉니다. 새 환경에서 `members`는 비워 둡니다.
5. 설정 확인과 연결 점검을 먼저 실행합니다. 두 번째 명령은 임시 터미널을 사용하지만 연결을 추가하지 않습니다. 누락된 방향이 있으면 종료 코드 2가 정상입니다.

```powershell
python -B mesh.py --check-config
python -B mesh.py --add desk laptop
```

6. 대상과 권한을 확인한 후 적용합니다. 처음 확인한 기기의 Orca 설치 ID와 Tailscale 기기 ID를 로컬 설정에 저장합니다. 다음 점검에서는 저장한 ID와 대조합니다.

```powershell
python -B mesh.py --add desk laptop --apply
python -B mesh.py
```

### 수동 점검과 자동 편입

| 작업 | 실행 방법 |
|---|---|
| 설정 문법만 검사 | `python -B mesh.py --check-config` |
| 등록된 모든 방향의 실제 접속 확인 | `python -B mesh.py` |
| 기존 명단의 누락된 연결 복구 | `python -B mesh.py --apply` |
| 한 번만 새 구성원 추가 | 컨트롤러에 먼저 등록한 뒤 `python -B mesh.py --add studio --apply` |
| Windows에서 대화형 실행 | `OrcaMesh.cmd` 더블클릭 |
| 로그인 후 자동 편입 | [데스크톱 앱 설치 및 운영](desktop.md) |

수동 복구는 의도적으로 제거한 연결까지 다시 만들 수 있습니다. 변경 없이 점검하려면 `--apply`를 생략합니다. 종료 코드 0은 성공, 1은 실행 오류, 2는 미완료입니다.

## 설정과 개인정보

[설정 항목 및 이전 방법](configuration.md)에서 파일 위치, 사용자 경로, 등록처, 포트, 기기 ID를 설명합니다. 실제 `mesh.conf` 및 PC별 `desktop.conf`는 개인 파일입니다. Git에는 가상 이름이 들어 있는 `mesh.conf.example`만 넣습니다. 실행 파일, 로그, 발급된 링크, 실제 패키지, 기기 명단은 공개하지 마세요.

## 테스트

```powershell
python -B -m unittest -v test_config test_mesh desktop.test_desktop
```

테스트는 임시 설정과 가짜 CLI, 루프백 통신을 사용합니다. 실제 기기를 페어링하거나 시작 항목을 설치하지 않습니다. Windows PowerShell이 없는 환경에서는 Windows 전용 검사를 건너뜁니다.

- [구성 파일과 마이그레이션](configuration.md)
- [데스크톱 앱 설치·점검·중지](desktop.md)
- [Orca CLI 공식 문서](https://orca.dev/docs/cli/reference) · [원격 서버 연결](https://orca.dev/docs/remote-servers)
