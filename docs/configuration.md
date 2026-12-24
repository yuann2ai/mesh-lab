# 개인 설정

`mesh.conf`는 UTF-8 JSON 파일입니다. [mesh.conf.example](../mesh.conf.example)을 복사한 뒤 편집하세요. 경로에 공백이 있어도 됩니다. Windows에서는 JSON의 역슬래시를 두 번 쓰거나 `/`를 사용합니다.

## 설정 파일을 찾는 순서

1. 명령행에서 지정한 `--config`
2. 환경 변수 `ORCA_MESH_CONFIG`
3. 사용자 홈의 `.orca-mesh/mesh.conf`

```powershell
python -B mesh.py --config "$HOME/.orca-mesh/mesh.conf" --check-config
```

프로젝트 루트에 별도 `mesh.conf`를 둔다면 `--config .\mesh.conf`로 명시하세요. 저장소 안에 있는 임의의 파일이 실행 경로가 되지 않도록 기본으로는 사용자 홈을 조회합니다. `--config`는 `desktop/prepare.py`와 `desktop/deliver.py`에도 사용할 수 있습니다. 사용자별 폴더에 두고 다른 사용자가 수정할 수 없게 관리하세요.

## 항목

| 필드 | 의미 |
|---|---|
| `version` | 설정 형식 버전. 현재 1입니다. |
| `self` | 현재 컨트롤러의 Orca 이름입니다. 다른 PC에 저장할 이름으로도 사용합니다. |
| `registrars` | 컨트롤러 외에 등록 권한을 줄 PC 이름 배열입니다. 컨트롤러에서만 편입하려면 `[]`로 둡니다. 같은 이름을 두 번 쓰거나 `self`를 넣지 않습니다. |
| `report_port` | 데스크톱 앱의 상태 보고용 TCP 포트입니다. 기본값은 47833입니다. |
| `paths.orca` | 컨트롤러의 Orca CLI 경로입니다. 빈 값이면 `ORCA_CLI_COMMAND`를 우선 사용하고 그다음 PATH를 조회합니다. |
| `paths.tailscale` | 컨트롤러의 Tailscale CLI 경로입니다. 비어 있으면 PATH에서 찾습니다. |
| `paths.pythonw` | Windows 컨트롤러의 창 없는 Python 실행 파일입니다. 비어 있으면 패키지를 만든 Python과 같은 디렉터리에서 찾습니다. |
| `paths.staging` | 비공개 설치 패키지를 생성할 디렉터리입니다. 기본값은 설정 파일이 있는 디렉터리 아래 `packages`입니다. |
| `members` | 컨트롤러를 포함한 이름별 기기 신원입니다. 등록 권한과 별도로 관리합니다. |

`paths`의 값에는 `~`와 환경 변수를 사용할 수 있습니다. 상대 경로는 **설정 파일이 있는 폴더**를 기준으로 해석합니다. 클라이언트의 로컬 앱 경로는 대상 사용자 계정에서 확인합니다. 원격 PC에 컨트롤러의 실행 경로를 복사할 필요가 없습니다.

### 기기 ID

처음에는 `"members": {}`를 사용합니다. `--add 이름 --apply`로 등록하면 실제 값이 채워집니다. 아래는 형태를 설명하기 위한 가상 값입니다.

```json
{
  "members": {
    "hub": {
      "installation": "example-orca-installation",
      "tailnet_id": "example-tailscale-device"
    }
  }
}
```

- `installation`은 해당 PC의 Orca 설치 ID입니다. 매번 바뀔 수 있는 런타임 ID와 구별합니다.
- `tailnet_id`는 Tailscale 기기 ID입니다. 표시 이름과 IP 주소만으로 동일 기기라고 판정하지 않습니다.
- 이름이나 ID가 충돌하면 새로 페어링하지 않습니다. PC 교체나 재설치가 원인이라면 기존 접근 권한을 먼저 점검하고 실제 기기의 신원을 확인한 후 명단을 정리하세요.
- 페어링 코드, 비밀번호, 접근 토큰은 이 파일에 넣지 않습니다.

## 기존 설정 이전

이전 수동 도구가 생성한 `~/.orca-mesh/members.json`이 있는 경우, 예시 파일 복사 대신 아래 명령을 사용합니다.

```powershell
python -B mesh.py --import-legacy
python -B mesh.py --check-config
```

기존 명단을 읽고, Windows에 기존 `%LOCALAPPDATA%/OrcaMesh/desktop.json`이 있으면 컨트롤러와 등록처의 설치 ID 지문을 대조합니다. 일치하는 경우에만 등록처, 보고 포트, 실행 경로를 가져옵니다. 데스크톱 설정이 없으면 원격 등록처 목록을 비워 둡니다. 기존 명단과 설정은 수정하지 않으며, 같은 이름의 대상 파일을 덮어쓰지 않습니다.

이미 `mesh.conf`가 있다면 다른 경로를 지정해 비교할 수 있습니다.

```powershell
python -B mesh.py --config "$HOME/.orca-mesh/review.conf" --import-legacy
```

이전 작업은 **그 시점의 설정을 복사**합니다. 이전 버전의 앱이 실행 중이면 계속 자체 명단을 갱신합니다. 두 버전에서 동시 편입을 진행하지 마세요. 실제 전환 전에는 최신 명단을 다시 대조하고, 새 설정으로 패키지를 만든 뒤 데스크톱 앱을 전환합니다. 앱의 등록처·포트와 설정이 다르면 컨트롤러가 동작을 중지합니다.

## 공개 전 점검

`.gitignore`에는 개인 `.conf` 파일, JSON 상태, 잠금 파일, 빌드 산출물이 포함돼 있습니다. 예시 파일은 공개 대상이므로 항상 가상 값만 사용합니다. 커밋 전에 `git diff --cached`와 `git ls-files`로 대상 파일을 확인하세요. 개인 설정과 패키지는 저장소 외부에 보관합니다.
