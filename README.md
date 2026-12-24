# Mesh Lab

Orca 서버를 한 번 등록하면 지정한 PC들이 서로 원격 작업을 할 수 있도록 **누락된 방향의 연결만 추가**하는 도구입니다. Windows 컨트롤러와 Windows·macOS 등록용 앱, 수동 점검 CLI가 들어 있습니다.

> [!IMPORTANT]
> 자동 편입을 켜면 등록처에서 추가한 새 서버에 기존 PC들의 원격 터미널 접근 권한이 생깁니다. 모든 구성원이 서로를 신뢰할 수 있는 환경에서만 사용하세요. Tailscale에 기기가 보인다는 이유만으로 편입하지는 않습니다.

## 동작 방식

- **컨트롤러**는 등록 내역을 확인하고, 새 연결을 만들고, 양쪽의 서버 ID를 검증합니다.
- **등록처**는 새 서버를 추가할 권한이 있는 PC입니다. 컨트롤러 자신과 `registrars`에 지정한 PC만 해당합니다.
- **일반 구성원**은 메쉬에 참여합니다. 새로 들어온 PC는 자동으로 등록 권한을 받지 않습니다.

예를 들어 3대가 완전히 연결돼 있으면 방향별 연결은 6개입니다. 등록처 한 곳에 4번째 PC를 추가하면 그 방향을 포함해 7개가 됩니다. 나머지 5개가 추가되면 총 12개입니다. 전체 목표는 `N × (N − 1)`입니다.

## 시작하기

1. 각 PC에 Orca와 Tailscale을 설치하고 로그인합니다. Orca 터미널에서 `orca`를 실행할 수 있어야 합니다. 각 PC에 로컬 작업공간을 최소 하나 열어 둡니다.
2. Windows 컨트롤러에서 다른 초기 PC를 각각 한 번씩 Orca의 **설정 → 원격 Orca 서버 → 서버 추가**에 등록합니다. Tailscale IPv4 주소를 사용합니다. 이름은 짧은 영문 소문자, 숫자, 하이픈, 밑줄로 정합니다.
3. 컨트롤러에서 Python 3.9 이상과 `tailscale` CLI가 실행되는지 확인합니다. 저장소 루트의 PowerShell에서 다음 명령으로 개인 설정을 만듭니다. 기존 설정이 있는 경우 [설정 이전](docs/configuration.md#기존-설정-이전)을 먼저 확인하세요.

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

4. `mesh.conf`를 UTF-8 JSON으로 편집합니다. [예시 파일](mesh.conf.example)의 `hub`는 컨트롤러 이름, `desk`와 `laptop`은 실제 Orca에 저장한 이름으로 바꿉니다. 새 환경에서 `members`는 비워 둡니다.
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
| 로그인 후 자동 편입 | [데스크톱 앱 설치 및 운영](docs/desktop.md) |

수동 복구는 의도적으로 제거한 연결까지 다시 만들 수 있습니다. 변경 없이 점검하려면 `--apply`를 생략합니다. 종료 코드 0은 성공, 1은 실행 오류, 2는 미완료입니다.

## 설정과 개인정보

[설정 항목 및 이전 방법](docs/configuration.md)에서 파일 위치, 사용자 경로, 등록처, 포트, 기기 ID를 설명합니다. 실제 `mesh.conf` 및 PC별 `desktop.conf`는 개인 파일입니다. Git에는 가상 이름이 들어 있는 `mesh.conf.example`만 넣습니다. 실행 파일, 로그, 발급된 링크, 실제 패키지, 기기 명단은 공개하지 마세요.

## 테스트

```powershell
python -B -m unittest -v test_config test_mesh desktop.test_desktop
```

테스트는 임시 설정과 가짜 CLI, 루프백 통신을 사용합니다. 실제 기기를 페어링하거나 시작 항목을 설치하지 않습니다. Windows PowerShell이 없는 환경에서는 Windows 전용 검사를 건너뜁니다.

- [구성 파일과 마이그레이션](docs/configuration.md)
- [데스크톱 앱 설치·점검·중지](docs/desktop.md)
- [Orca CLI 공식 문서](https://orca.dev/docs/cli/reference) · [원격 서버 연결](https://orca.dev/docs/remote-servers)
