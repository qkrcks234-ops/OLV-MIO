# OLV-MIO

[Open-LLM-VTuber](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber)용 프론트엔드입니다.
[Open-LLM-VTuber-Web](https://github.com/Open-LLM-VTuber/Open-LLM-VTuber-Web)을 기반으로 하며,
Electron 데스크톱 앱과 웹 버전 두 가지로 빌드됩니다.

- Live2D(Cubism SDK) 캐릭터 렌더링, 표정, 립싱크
- 음성 감지(VAD) 기반 실시간 대화, 텍스트 채팅
- 창 모드 / 데스크톱 펫 모드(투명 오버레이)
- 채팅 기록, 캐릭터 전환, 그룹 세션, 화면·카메라 공유

AI 기능은 백엔드 서버(기본값 `ws://127.0.0.1:12393/client-ws`)에 연결해야 동작합니다.
주소는 앱 설정에서 바꿀 수 있습니다.

## 개발

Node.js 20 이상이 필요합니다.

```bash
npm install
npm run dev        # Electron 앱 개발 모드
npm run dev:web    # 웹 버전 개발 서버 (http://localhost:3000)
```

## 검사

```bash
npm run lint       # ESLint
npm run typecheck  # main/preload + renderer 타입 검사 (vendored Cubism SDK 오류는 제외)
```

푸시와 PR마다 GitHub Actions(`.github/workflows/check.yml`)가 lint, typecheck, 빌드를 실행합니다.

## 빌드

```bash
npm run build:win     # Windows 설치 파일
npm run build:mac     # macOS dmg
npm run build:linux   # AppImage / snap / deb
npm run build:web     # dist/web 정적 파일
```

결과물은 `release/<버전>/`(데스크톱) 또는 `dist/web/`(웹)에 생성됩니다.

## 릴리스

`package.json`의 버전을 올린 뒤 같은 버전의 태그를 푸시하면
`.github/workflows/build.yml`이 Windows/macOS 빌드를 GitHub Release에 올리고 웹 버전을 `build` 브랜치(GitHub Pages)에 배포합니다.

```bash
git tag v1.2.2
git push origin v1.2.2
```

## 구조

| 경로 | 내용 |
| --- | --- |
| `src/main/` | Electron 메인 프로세스: 창/펫 모드 관리, 트레이·컨텍스트 메뉴, IPC |
| `src/preload/` | 렌더러에 노출하는 API. 허용된 IPC 채널만 통과 |
| `src/renderer/src/` | React 앱: context(상태), hooks, services(WebSocket), components |
| `src/renderer/WebSDK/` | Live2D Cubism SDK (외부 코드, 가급적 수정하지 않음) |
| `vite.shared.ts` | Electron/웹 빌드가 공유하는 Vite 설정 (alias, 정적 파일 복사, CSP) |

## 라이선스

[LICENSE](LICENSE)를 참고하세요. Live2D Cubism SDK는 Live2D Inc.의 라이선스를 따릅니다
(`src/renderer/WebSDK/Core/LICENSE.md`, `src/renderer/WebSDK/Framework/LICENSE.md`).
