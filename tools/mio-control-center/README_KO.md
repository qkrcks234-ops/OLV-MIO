# MIO Control Center 1.5.2

## 저장소 소스로 실행

이 폴더에서 Windows PowerShell로 `powershell.exe -NoProfile -STA -File .\MIO-Control-Center.ps1`을 실행합니다. 설정 화면의 개발 프로젝트, Python, GPT-SoVITS 및 OLV 앱 경로를 로컬 환경에 맞게 지정합니다. 런처는 이 폴더의 `config.json`에 설정을 저장합니다.

GUI 실행 파일이 필요하면 x64 Visual Studio 개발자 명령 환경에서 이 폴더로 이동한 뒤 아래 명령을 실행합니다. `Start-MIO-Control-Center.bat`은 같은 폴더에 있는 빌드 결과를 실행합니다.

```powershell
cl.exe /nologo /O1 /GS- /TC source\launcher.c /link /NODEFAULTLIB /ENTRY:mainCRTStartup /SUBSYSTEM:WINDOWS /OUT:MIO-Control-Center.exe kernel32.lib shell32.lib user32.lib
```

실행 옵션의 LLM 모델 목록은 12394 개발 서버의 설치 모델 목록을 사용합니다. 설정 진입과 트레이 복원, 서버 재연결 시 갱신되며 `목록 새로고침` 버튼으로 직접 갱신할 수 있습니다.

## 업데이트
기존 Control Center를 완전히 종료하고 이 ZIP을 기존 폴더에 풀어 덮어씁니다. config.json과 logs 폴더는 그대로 유지합니다. 앞으로는 **MIO-Control-Center.exe**를 실행하고 UAC에 동의하세요. BAT 파일은 이전 바로가기 호환용으로만 포함되며 잠깐 콘솔이 보일 수 있습니다. EXE와 PS1, ICO는 같은 폴더에 있어야 합니다. EXE는 64비트 Windows용 GUI 실행기이며, 기존 PowerShell/WPF 본체를 숨김 상태로 실행합니다.

## 트레이
- 전용 보라색 M 아이콘을 등록합니다. 숨김 영역 위치는 Windows 설정에서 결정합니다.
- 설정의 Windows 숨김 아이콘 설정 열기 → 기타 시스템 트레이 아이콘 → 숨겨진 아이콘 메뉴 켜기 → MIO/Windows PowerShell 항목의 상시 표시 끄기. 또는 아이콘을 ∧ 안으로 이동합니다.
- 왼쪽 숨김 트레이로 보내기 버튼으로 창을 숨깁니다. 설정에서 X 동작을 선택하고 저장할 수 있습니다. 기존 설정은 보존됩니다. 트레이 더블클릭 또는 우클릭 열기로 복원하고 완전히 종료로 런처만 종료합니다.
- 모달 ShowDialog 대신 독립 WPF Application.Run 및 명시적 Shutdown 사용. 창 숨김과 앱 종료를 분리했습니다.

## 콘솔
- EXE는 Windows GUI 서브시스템이며 관리자 PowerShell을 Hidden으로 시작합니다.
- 서비스와 웹 빌드는 기존 CreateNoWindow 및 파일 리디렉션 경로 사용. taskkill/netstat도 창 없는 실행과 출력 캡처로 변경했습니다. OLV의 배치/PS1 실행도 숨김으로 요청합니다. 실제 GUI 앱 화면은 정상 표시됩니다.
- 이미 다른 콘솔에서 실행한 서비스는 소급해서 숨기지 않습니다. 종료하고 새 런처에서 실행하세요. 개별 로그 초기화 및 기존 포트 기반 종료는 유지됩니다.
- 12393 서버 자체는 관리하지 않지만 공유 Ollama/GPT-SoVITS 종료 시 그 서버의 응답에도 영향을 줄 수 있습니다.

## 검증
EXE의 PE x64 GUI 형식 및 import 검사, XAML XML 파싱과 버튼 연결 정적 검사. Windows에서 UAC, 실제 트레이 등록/복원, 서비스 및 하위 프로세스 창 유무는 실행 검증하지 못했습니다. EXE는 서명되지 않았으며 시작 실패 시 startup-error.log를 확인하세요. Windows가 보안 경고를 표시할 수 있습니다. launcher.c는 EXE 소스입니다.


## 1.5.1 변경 사항
- Live Console 하단에 `전체 초기화` 버튼을 추가했습니다.
- 한 번 확인하면 MIO Backend, GPT-SoVITS, Ollama, Web Build, Launcher의 5개 로그 패널을 동시에 초기화합니다.
- 패널별 초기화 버튼은 그대로 유지됩니다.
- 초기화는 화면 표시 기준이며 로그 파일 자체를 삭제하지 않습니다. 실행 중인 서비스의 로그 수집도 계속됩니다.


## 1.5.2 변경 사항
- 5개 로그 패널 각각에 `복사` 버튼 추가. 현재 표시된 로그(최근 최대 45줄 및 진행 중인 줄)를 클립보드에 복사합니다. 전체 파일 복사는 아닙니다.
- 대시보드와 사이드바에 OLV 앱 완전 종료 버튼 추가. 설정의 실제 .exe 경로 또는 해당 .exe 바로가기를 기준으로 같은 실행 파일의 프로세스를 강제 종료합니다. 일반 Python/Node/Electron 등 공용 실행 파일이나 스크립트는 안전상 종료 대상에서 제외합니다.
- OLV 앱 종료는 MIO 백엔드, GPT-SoVITS, Ollama, 브라우저와 별개입니다. 기존 전체 종료 동작은 변경하지 않았습니다.
- 강제 종료 시 앱에서 저장하지 않은 상태는 유실될 수 있습니다.
- 기존 1.5.1 EXE와 아이콘은 변경하지 않았습니다. 기존 config.json을 보존하세요.
- XAML XML 및 이벤트 연결 검사 완료. Windows 실기 테스트는 하지 못했습니다.
