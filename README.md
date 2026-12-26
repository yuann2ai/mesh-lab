# Mesh Lab

**메인 PC가 꺼져 있어도, 등록 권한이 있는 PC 한 대와 새 PC가 온라인이면 가입을 진행할 수 있습니다.** 두 PC에서 같은 확인 코드를 대조하고 승인하면, 각 기기가 서명된 명단을 저장하고 필요한 Orca 접속 방향을 확인합니다. 꺼져 있던 PC는 복귀한 뒤 이 기록을 받아 따라잡습니다.

[단계별 그림 · HTML 원본](docs/mesh-steps.html)  ·  [설치와 운영](docs/distributed.md)  ·  [기존 중앙형 v1 안내](docs/legacy-v1.md)

그림 파일을 내려받아 브라우저로 열면 가입을 시작하는 쪽, 기존 PC의 전원 상태, 승인 보류와 재개를 바꿔 볼 수 있습니다. 외부 연결 없이 동작하는 모의 화면입니다. 예시는 기존 7대와 새 PC 1대입니다.

> [!IMPORTANT]
> 가입하면 모든 구성원이 서로의 Orca 원격 터미널에서 작업할 수 있습니다. 직접 관리하는 기기만 승인하세요. 새 PC에도 Orca Mesh 2가 필요합니다. 설치 파일은 네트워크로 자동 배포되지 않습니다.

## 어디서 시작하나요?

| 시작하는 PC | Windows 트레이 또는 macOS 메뉴 막대에서 할 일 |
| --- | --- |
| 메인 PC 또는 다른 등록처 | **새 PC 초대**에서 새 PC의 Tailscale IPv4 주소를 입력합니다. |
| 새 PC | **기존 PC에 가입 요청**에서 켜져 있는 등록처 한 대의 주소를 입력합니다. |
| Orca에서 직접 서버를 추가한 PC | 실행 중인 앱이 새 등록 한 건을 감지하면 검토를 시작합니다. 이미 등록돼 있었거나 여러 대를 추가했다면 위 메뉴에서 상대를 고릅니다. |

양쪽의 **가입 요청 검토**에서 기기 이름과 확인 코드를 대조합니다. 두 쪽이 모두 승인해야 명단이 전달됩니다. Tailscale에 보이는 기기를 일괄 등록하지 않습니다. 한 번 승인된 새 PC에는 일반 멤버 권한이 부여됩니다.

## 등록과 연결은 어떻게 다른가요?

`A → B`는 A에서 B로 Orca 원격 작업이 가능하다는 뜻입니다. 양방향은 두 번의 독립적인 확인이 필요합니다. 가입 직후에는 명단에 있더라도 연결이 아직 준비 중일 수 있습니다.

```mermaid
flowchart TD
    Main["메인 PC에서 초대"] --> Review["상대 기기와 확인 코드 대조"]
    Desk["다른 등록처에서 초대"] --> Review
    New["새 PC에서 가입 요청"] --> Review
    Saved["실행 중 Orca 서버 한 건 추가 감지"] --> Review
    Review --> Gate{"양쪽 모두 승인했나요?"}
    Gate -->|보류 또는 거절| Wait["기존 메쉬 명단 유지"]
    Gate -->|승인| Sign["등록처가 가입 기록에 서명"]
    Sign --> Save["등록처와 새 PC가 각자 mesh.conf 저장"]
    Save --> First["등록처 → 새 PC 확인"]
    First --> Return["새 PC → 등록처 확인"]
    Save --> Sync["온라인 멤버 사이에 승인 기록 교환"]
    Sync --> More["멤버별 양방향을 확인하고 누락된 방향만 연결"]
    Sync --> Wake["오프라인 PC가 복귀하면 다시 동기화"]
    Wake --> More
```

### 메인 PC가 꺼진 경우

예시에서 `hub`가 메인 PC, `desk`가 다른 등록처, `studio`가 새 PC입니다. 가입을 승인한 `desk`마저 꺼지더라도 `studio`가 가진 서명 기록으로 복귀한 기기가 검증할 수 있습니다.

```mermaid
sequenceDiagram
    participant D as 등록처 desk
    participant S as 새 PC studio
    participant H as 메인 PC hub
    Note over D,H: hub 오프라인
    alt 기존 등록처에서 시작
        D->>S: 새 PC 초대
    else 새 PC에서 시작
        S->>D: 가입 요청
    end
    Note over D,S: 양쪽에서 같은 코드 확인 후 승인
    S-->>D: 이 그룹 가입에 대한 기기 서명
    D-->>S: 서명된 가입 기록과 그룹 정책
    Note over D,S: 각자 명단을 저장
    D->>S: Orca 접속과 설치 ID 확인
    S->>D: 반대 방향도 확인
    Note over S,H: hub 복귀
    S-->>H: 가입 기록 전달
    H-->>S: 서명과 기존 명단 대조
    H->>S: Orca 접속 확인
    S->>H: 반대 방향 확인
```

그룹 정책의 `primary`는 동기화할 때 우선 확인하는 PC입니다. 가입은 새 PC와 직접 만난 등록처가 처리합니다. 이미 승인된 기기들은 다른 멤버와도 직접 기록을 교환합니다. 권한이 없는 일반 멤버 한 대만 남은 경우에는 기존 기록을 전달할 수 있고 새 가입 승인은 등록처가 돌아올 때까지 기다립니다.

## 내 PC에 어떤 정보가 남나요?

- `client.conf`에는 이 PC의 별명, Orca와 Tailscale CLI 경로, 통신 포트를 저장합니다.
- `mesh.conf`에는 그룹 정책, 서명된 가입·차단 기록, 이 PC의 방향별 접속 확인 결과를 저장합니다. 새 기기는 승인된 기록을 검증해 자기 파일을 만듭니다.
- `identity.key`는 이 PC의 개인키입니다. `authority.key`는 최초 등록처를 인증하는 소유자 전용 키로 별도 보관합니다. 두 파일 모두 다른 PC로 복사하거나 Git에 올리지 마세요.
- `health.json`은 이 PC의 동기화 상태와 수치만 담습니다. Orca 페어링 링크와 개인 경로는 명단에 포함하지 않습니다.

메쉬는 `N × (N − 1)`방향입니다. 기존 7대에 1대를 더하면 기존 42방향에 14방향을 확인해 총 56방향이 됩니다. 앱 메뉴의 송신과 수신은 **현재 PC 기준**입니다.

## 빌드와 검증

[운영 안내](docs/distributed.md)에 Windows x64와 macOS 빌드, 최초 그룹 생성, 일반 PC 추가, 백업 및 차단 절차가 있습니다. v1 컨트롤러와 v2를 동시에 실행하지 마세요.

```sh
go test ./distributed
go vet ./distributed
python -B -m unittest -q test_config test_mesh desktop.test_desktop
```

Go 테스트는 메모리 안의 가상 기기와 실제 TLS 연결을 사용합니다. 실제 Orca 등록을 바꾸지 않고 가입 양쪽의 승인, 단일 등록처, 오프라인 복귀, 중복과 위조 기록, 철회 후 재동기화, 수동 삭제한 연결을 확인합니다.
