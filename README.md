# claude-task-router

Claude Code에 작업을 시키면 **가장 먼저 그 작업에 맞는 스킬을 골라 적용하고, 멈추지 않고 바로 결과물을 내는** 라우터 스킬입니다.

플러그인·스킬을 많이 켜 두면 에이전트 목록과 스킬 설명이 매 턴 컨텍스트를 차지하고, 비슷한 후보끼리 헷갈려 선택 품질이 떨어집니다. task-router는 평소엔 라우터 하나만 켜 두고, 작업마다 필요한 스킬의 `SKILL.md`를 직접 읽어 적용합니다. 스킬은 텍스트 지침이라 켜지 않아도 읽기만 하면 되므로 `/reload-plugins`가 필요 없습니다.

## 작업을 시키면 일어나는 일

```
요청 ─▶ 훅이 "라우터 먼저" 리마인더 주입
      ─▶ 작업 분해 (결과물·영역·단계·영어 키워드)
      ─▶ 카탈로그 검색: 설치된 플러그인 + 마켓플레이스 사본 + 꺼 둔 스킬 + GitHub에서 받은 스킬
      ─▶ 상위 후보 비교 (결과물 적합성 · 신뢰도 · 즉시 사용 가능 · 진행을 막지 않는지)
      ─▶ 맞는 게 없으면 GitHub 검색 → 받아서 자동 실행 코드 검사
      ─▶ 고른 SKILL.md를 읽고 같은 턴에 작업 진행
      ─▶ 답변 끝에 요약
```

답변 끝 요약 예시:

```
🧭 라우터 요약
- 적용: frontend-design — 범용 UI 작업이라 브랜드 인터뷰형보다 적합
- 방법: 미적 방향을 먼저 정하고 타이포·색 대비 규칙대로 구현
- 결과: src/pages/landing.tsx
```

## 설치

필요: Claude Code, Python 3.8+, (GitHub 검색용) 로그인된 [`gh`](https://cli.github.com/)

```bash
git clone https://github.com/funnyhyuny/claude-task-router.git
python3 claude-task-router/task-router/router.py setup    # 스킬 복사 + 훅 등록 + config 생성
python3 ~/.claude/skills/task-router/router.py enforce    # 기본 상태 적용 (아래 주의)
```

그다음 Claude Code를 새로 엽니다.

> **주의:** `enforce`와 세션 시작·종료 훅은 `always_on_plugins`에 없는 플러그인을 모두 끄고, `~/.claude/skills/`의 다른 스킬을 `~/.claude/skills-off/`로 옮깁니다. 지우지는 않습니다. `settings.json`은 바꾸기 전에 `~/.claude/task-router/backup/`에 백업합니다(최근 10개).

## 설정

`~/.claude/task-router/config.json`

```json
{
  "always_on_plugins": ["caveman@caveman", "ponytail@ponytail"],
  "trusted_marketplaces": ["claude-plugins-official", "anthropic-agent-skills"]
}
```

| 키 | 뜻 |
|---|---|
| `always_on_plugins` | 라우터와 함께 항상 켜 둘 플러그인 (`이름@마켓플레이스`) |
| `trusted_marketplaces` | 확인 없이 자동 설치할 마켓플레이스 |

## 자동 설치 정책

| 대상 | 처리 |
|---|---|
| 신뢰 마켓플레이스의 플러그인 | 자동 설치, 쓴 뒤 꺼 둠 (지우지 않음) |
| GitHub 저장소 중 스킬만 있는 것 | `~/.claude/task-router/library/`에 받아 바로 읽고 적용 |
| 훅·MCP·LSP 등 자동 실행 코드가 있는 외부 플러그인 | 작업은 차선책으로 끝내고, 마지막에 한 줄로 설치 여부 확인 |

받은 저장소의 스크립트는 자동 실행하지 않습니다. 실행 전에 내용을 읽습니다.

## 명령

```bash
R=~/.claude/skills/task-router/router.py
python3 $R search <영어 키워드...> [-n 15]   # 후보 찾기
python3 $R show <id>                         # 후보 자세히
python3 $R gh <키워드...>                     # GitHub 저장소 찾기 (별 순)
python3 $R fetch <owner/repo>                # 라이브러리에 받고 위험 요소 검사
python3 $R install <plugin@marketplace>      # 정책 검사 후 설치
python3 $R enable <plugin@marketplace>       # MCP·에이전트가 필요할 때만
python3 $R enforce                           # 기본 상태로
python3 $R build                             # 카탈로그 다시 만들기
python3 $R selftest                          # 자체 점검 (가짜 HOME에서만 실행)
python3 $R uninstall                         # 훅 제거 (파일은 남김)
```

## 한계

- 라우팅은 Claude의 판단입니다. 훅이 매 요청 상기시키지만 100% 강제는 아닙니다.
- 플러그인의 MCP 도구·에이전트가 꼭 필요하면 그 플러그인을 켜고 `/reload-plugins`를 해야 합니다. 그 도구 없이 되는 부분을 먼저 진행합니다.
- 카탈로그 설명이 대부분 영어라 검색은 영어 키워드로 합니다.
