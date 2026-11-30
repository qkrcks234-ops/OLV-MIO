# Web TypeScript 검사 구조

기준 커밋: `3d57a9a` (Open-LLM-VTuber 1.2.1).
검증 환경: Node.js 22.20.0, npm 11.6.1, TypeScript 5.5.4, Vite 5.4.18.

## 조사 결과

- 수정 전 오류 586개 / 40개 파일을 재현했다. WebSDK는 582개 / 36개 파일,
  애플리케이션은 미사용 선언 오류 4개 / 4개 파일이었다.
- `tsconfig.web.json`은 `tsconfig.app.json`을 상속한다. 루트 `tsconfig.json`의
  `strict: false`는 프로젝트 참조를 통해 전파되지 않으므로 웹 검사에 적용되지 않는다.
- 기존 include가 renderer 전체를 포함하고 SDK alias도 `.ts` 구현을 가리켰다.
  앱의 상대 경로 import도 SDK 구현을 가져오므로 exclude만으로 분리할 수 없다.
- 앱에서는 `strict`, `strictNullChecks`, `strictPropertyInitialization`,
  `noUnusedLocals`, `noUnusedParameters`가 활성화되어 있었다.
  `noUncheckedIndexedAccess`는 기존에도 비활성 상태이며 이번에도 변경하지 않았다.
- SDK의 `Framework/tsconfig.json`은 `noImplicitAny`와
  `useUnknownInCatchVariables`를 켜지만 strict 전체, 미사용 검사,
  switch fallthrough 검사를 켜지 않는다.
- `skipLibCheck`는 이미 true였으며 SDK `.ts` 구현 오류를 해결하지 못했다.
- 원래 `typecheck:web`는 tsc를 실행하고 `build:web`는 Vite만 실행한다.
  빌드 workflow도 `build:web`를 호출하므로 빌드 성공이 타입 검사 성공을 뜻하지 않는다.
- 작업 시작 시 복제한 Git index와 작업 트리 기준 변경 사항은 없었다.
  원본 경로의 쓰기 제한 때문에 수정과 빌드 검증은 별도 작업 복제본에서 수행했다.

## 검사 방식

`npm run typecheck:web`는 다음 두 검사를 모두 실행하고 하나라도 실패하면
종료 코드 1을 반환한다. SDK 오류를 허용 목록으로 숨기거나 성공으로 바꾸지 않는다.

1. `tsconfig.websdk.json`으로 SDK 소스를 검사하고 `.typecheck/websdk`에
   선언 59개를 생성한다. JS는 생성하지 않는다. 매번 기존 선언을 지워 오래된
   타입이 남지 않게 하고, incremental cache 없이 다시 생성한다.
2. `tsconfig.web.json`으로 앱을 기존 strict 규칙에 따라 검사한다.
   SDK alias는 생성된 선언을 가리키며 Core 전역 선언은 원본 `.d.ts`를 사용한다.

SDK 설정만 `strictNullChecks`, `strictPropertyInitialization`,
`strictFunctionTypes`, `noUnusedLocals`, `noUnusedParameters`,
`noFallthroughCasesInSwitch`를 false로 설정해 SDK 자체 설정과 맞췄다.
나머지 strict 검사는 유지한다. 앱의 `tsconfig.app.json`은 변경하지 않았다.

SDK의 `noEmitOnError: false`는 진단이 있어도 선언을 생성해서 앱 검사까지
수행하기 위한 설정이다. SDK 컴파일러의 실패 종료 코드는 보존하며,
전체 명령은 실패한다. `noCheck`, 새 `@ts-nocheck`, 새 `any`는 추가하지 않았다.

SDK만 확인하려면 `npm run typecheck:sdk`를 사용한다. 선언 생성 후 앱만
다시 확인하려면 다음을 실행한다.

```powershell
node node_modules/typescript/bin/tsc --noEmit -p tsconfig.web.json --composite false
```

새 앱 코드에서 SDK를 가져올 때는 `@cubismsdksamples/*` 또는 `@framework/*`를
사용한다. SDK `.ts`로 향하는 상대 경로 import는 다시 구현 검사를 끌어들인다.
Vite와 Electron의 기존 alias는 원본 SDK 구현을 계속 가리킨다.

## 수정한 앱 코드

- 사용하지 않는 `React`, `useEffect`, `ModeType`, `Live2DModel`을 제거했다.
- 미사용 `confUid` 바인딩만 제거하고 `useConfig()` 호출은 유지했다.
  기존 Context 구독과 Provider 검증 동작을 유지하기 위함이다.
- SDK를 직접 참조하던 상대 경로 import 6개를 기존 alias로 변경했다.
- 모델 로딩, 표정, 모션, 파라미터 처리 구현은 변경하지 않았다.

## 검증 결과와 남은 오류

| 검사 | 결과 |
| --- | --- |
| `npm run typecheck:web` | 실패, SDK 오류 3개 / 앱 오류 0개 |
| 앱 단독 strict 검사 | 통과 |
| SDK 원래 Framework 설정 검사 | 동일한 오류 3개 재현 |
| `npm run build:web` | 성공, 2048개 모듈, 정적 파일 8개 복사, 9.57초 |
| `git diff --check` | 통과 |
| 앱 검사에 포함된 SDK 구현 `.ts` | 0개 |

남은 오류는 모두 `src/renderer/WebSDK/Framework/src/utils/cubismjsonextension.ts`의
37, 68, 78행에서 발생하는 TS2345이다. 배열로 좁혀진 값(`any[]`)을
`parseJsonArray(obj: Value)`에 전달하지만 배열은 SDK의 `Value` 클래스가 아니다.
이 오류는 SDK 원래 설정에서도 발생하는 기존 타입 선언 불일치다.
이 작업에서는 SDK를 억지로 수정하거나 오류를 숨기지 않았다.

임시 오류를 주입하여 앱의 값 대입, null, SDK 인수 타입, nullable 반환값,
존재하지 않는 SDK 메서드, 미사용 변수 검사가 모두 실패하는 것을 확인했다.
새 SDK 오류 역시 보고되며, SDK가 실패해도 앱 오류가 함께 표시되는 것을 확인했다.
검증용 파일은 제거했다.

SDK 소스, `package-lock.json`, 의존성 버전, Vite/Electron 빌드 설정은 변경하지 않았다.
빌드의 CJS API 사용 중단 안내, onnxruntime eval, 큰 chunk 경고는 남아 있다.

## 한계와 후속 작업

SDK JSON 변환기의 입력 타입을 별도 검토해야 전체 검사를 통과시킬 수 있다.
원시 JSON 값과 SDK `Value` 객체의 관계를 확인한 뒤 타입 수정을 검토해야 한다.

기존 SDK 파일 7개와 앱의 `use-live2d-model.ts` 1개에는 이미 `@ts-nocheck`가
존재한다. 이번 작업에서는 이를 늘리거나 제거하지 않았다. 앱 검사 통과는
이러한 기존 예외까지 모두 검증했다는 뜻은 아니다. SDK의 기존 `any`와
완전하지 않은 null 표기는 생성 선언에도 남을 수 있다.

SDK 실행 코드와 번들러 경로를 유지했으므로 기능 변경 가능성은 낮지만,
실제 백엔드 및 모델을 연결한 로딩·표정·모션·립싱크 동작은 실행 검증하지 않았다.

## 변경 파일

- `.gitignore`
- `package.json`
- `tsconfig.web.json`
- `tsconfig.websdk.json` (추가)
- `scripts/typecheck-web.cjs` (추가)
- `docs/web-typecheck.md` (추가)
- `src/renderer/src/main.tsx`
- `src/renderer/src/hooks/canvas/use-live2d-model.ts`
- `src/renderer/src/hooks/canvas/use-live2d-resize.ts`
- `src/renderer/src/hooks/utils/use-audio-task.ts`
- `src/renderer/src/hooks/sidebar/use-sidebar.ts`
- `src/renderer/src/components/sidebar/chat-history-panel.tsx`
- `src/renderer/src/context/live2d-config-context.tsx`
