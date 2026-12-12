#!/usr/bin/env python3
"""task-router: 스킬·플러그인 카탈로그 검색, GitHub 탐색·설치, 기본 상태(라우터+토큰절약 4개만 켜짐) 유지.

명령:
  search <영어 키워드...> [-n 15]   설치됨·마켓플레이스·라이브러리 전체에서 후보 찾기
  show <id>                          후보 하나의 경로·구성요소 자세히
  gh <키워드...>                     GitHub에서 스킬·플러그인 저장소 찾기 (별 순)
  fetch <owner/repo>                 저장소를 라이브러리에 받고 위험 요소 검사 (실행 안 함)
  install <plugin@marketplace> [--keep-on]   마켓플레이스 플러그인 설치 (정책 검사)
  enable <plugin@marketplace>        설치된 플러그인 켜기 (MCP·에이전트가 필요할 때만)
  enforce                            기본 상태로 되돌리기
  build                              카탈로그 다시 만들기
  log <작업 요약> <선택한 id...>     라우팅 기록
  setup                              설치: 스킬 복사 + 훅 등록 + config 생성
  uninstall                          훅 제거 (파일은 남김)
  hook-prompt | session              훅 전용
  selftest

설정: ~/.claude/task-router/config.json
  always_on_plugins     라우터와 함께 항상 켜 둘 플러그인 (plugin@marketplace)
  trusted_marketplaces  자동 설치를 허용할 마켓플레이스
"""
import json, math, os, re, shutil, subprocess, sys, time

H = os.path.expanduser("~")
C = os.path.join(H, ".claude")
DATA = os.path.join(C, "task-router")
CAT = os.path.join(DATA, "catalog.json")
LIB = os.path.join(DATA, "library")
LOG = os.path.join(DATA, "history.jsonl")
PLUG = os.path.join(C, "plugins")
SETTINGS = os.path.join(C, "settings.json")
SKILLS = os.path.join(C, "skills")
SKILLS_OFF = os.path.join(C, "skills-off")  # 스킬스위치 앱과 같은 위치·방식 (지우지 않고 옮김)
CONFIG = os.path.join(DATA, "config.json")
BACKUP = os.path.join(DATA, "backup")

ROUTER = "task-router"
KEEP_SKILL_DIRS = {ROUTER, "synced"}  # synced = claude.ai 동기화 스킬, 건드리지 않음
DEFAULT_CONFIG = {
    "always_on_plugins": [],
    # 공식 마켓플레이스는 자동 설치, 그 밖의 자동 실행 코드(훅·MCP·LSP)는 사용자 확인
    "trusted_marketplaces": ["claude-plugins-official", "anthropic-agent-skills"],
}


def load_config():
    c = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG, encoding="utf-8") as f:
            c.update(json.load(f))
    except (OSError, ValueError):
        pass
    return c


CFG = load_config()
ALWAYS_ON = set(CFG["always_on_plugins"])
TRUSTED_MK = set(CFG["trusted_marketplaces"])
STOP = set("a an the and or for of to in on with by is are be this that from as at it its your you use using when".split())


# ---------- 파싱 ----------
def read(path, n=None):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(n) if n else f.read()
    except OSError:
        return ""


def frontmatter(path):
    """SKILL.md·명령·에이전트 md 앞머리에서 name/description."""
    text = read(path, 6000)
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.S)
    out = {}
    if not m:
        return out
    lines = m.group(1).splitlines()
    i = 0
    while i < len(lines):
        km = re.match(r"^([A-Za-z_-]+):\s*(.*)$", lines[i])
        if km:
            key, val = km.group(1), km.group(2).strip()
            if val in (">", "|", ">-", "|-", ""):
                buf = []
                while i + 1 < len(lines) and (lines[i + 1].startswith((" ", "\t")) or not lines[i + 1].strip()):
                    i += 1
                    buf.append(lines[i].strip())
                val = " ".join(b for b in buf if b)
            out[key] = val.strip().strip('"').strip("'")
        i += 1
    return out


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def plugin_parts(root, skill_paths=None):
    """플러그인 폴더의 구성요소. skill_paths가 있으면 그 폴더만 스킬로 본다."""
    pj = load_json(os.path.join(root, ".claude-plugin", "plugin.json"), {}) or {}
    needs = []
    if os.path.exists(os.path.join(root, ".mcp.json")) or pj.get("mcpServers"):
        needs.append("mcp")
    if os.path.exists(os.path.join(root, "hooks", "hooks.json")) or pj.get("hooks"):
        needs.append("hooks")
    if pj.get("lspServers") or os.path.exists(os.path.join(root, ".lsp.json")):
        needs.append("lsp")
    agents = sorted(f[:-3] for f in os.listdir(os.path.join(root, "agents")) if f.endswith(".md")) \
        if os.path.isdir(os.path.join(root, "agents")) else []
    skills = []
    dirs = [os.path.normpath(os.path.join(root, p)) for p in skill_paths] if skill_paths else [os.path.join(root, "skills")]
    for d in dirs:
        for dp, dn, fn in os.walk(d):
            dn[:] = [x for x in dn if not x.startswith(".") and x != "node_modules"]
            if "SKILL.md" in fn:
                skills.append(os.path.join(dp, "SKILL.md"))
    cmds = []
    cd = os.path.join(root, "commands")
    if os.path.isdir(cd):
        for dp, dn, fn in os.walk(cd):
            cmds += [os.path.join(dp, f) for f in fn if f.endswith(".md")]
    return pj, needs, agents, skills, cmds


# ---------- 카탈로그 ----------
def add_plugin(entries, key, root, status, mk, desc="", skill_paths=None):
    pj, needs, agents, skills, cmds = plugin_parts(root, skill_paths)
    if agents:
        needs = needs + ["agents"]
    pname = key.split("@")[0]
    base = dict(plugin=key, mk=mk, status=status, needs=needs, trusted=mk in TRUSTED_MK)
    entries.append(dict(base, id="plugin:" + key, kind="plugin", name=pname,
                        desc=(pj.get("description") or desc)[:400], path=root,
                        extra=f"skills {len(skills)}, commands {len(cmds)}, agents {len(agents)}"
                              + (f" [{', '.join(agents[:12])}]" if agents else "")))
    for s in skills:
        fm = frontmatter(s)
        n = fm.get("name") or os.path.basename(os.path.dirname(s))
        entries.append(dict(base, id=f"skill:{pname}:{n}", kind="skill", name=n, desc=fm.get("description", "")[:400], path=s))
    for cpath in cmds:
        fm = frontmatter(cpath)
        n = os.path.basename(cpath)[:-3]
        entries.append(dict(base, id=f"command:{pname}:{n}", kind="command", name=n, desc=fm.get("description", "")[:300], path=cpath))


def build():
    entries = []
    enabled = (load_json(SETTINGS, {}) or {}).get("enabledPlugins", {}) or {}
    installed = (load_json(os.path.join(PLUG, "installed_plugins.json"), {}) or {}).get("plugins", {})
    for key, recs in installed.items():
        rec = recs[0] if isinstance(recs, list) and recs else recs
        root = (rec or {}).get("installPath", "")
        if os.path.isdir(root):
            add_plugin(entries, key, root, "on" if enabled.get(key) else "off", key.split("@")[-1])
    # 마켓플레이스에 있지만 설치 안 된 플러그인
    mdir = os.path.join(PLUG, "marketplaces")
    for d in sorted(os.listdir(mdir)) if os.path.isdir(mdir) else []:
        mj = load_json(os.path.join(mdir, d, ".claude-plugin", "marketplace.json"))
        if not mj:
            continue
        mk = mj.get("name") or d
        for p in mj.get("plugins", []):
            key = f"{p.get('name')}@{mk}"
            if key in installed:
                continue
            src = p.get("source")
            root = os.path.normpath(os.path.join(mdir, d, src)) if isinstance(src, str) else None
            if root and os.path.isdir(root):
                add_plugin(entries, key, root, "local", mk, p.get("description", ""), p.get("skills"))
            else:  # 원격 소스: 설치해야 내용이 보임
                entries.append(dict(id="plugin:" + key, kind="plugin", name=p.get("name"), plugin=key, mk=mk,
                                    status="remote", needs=[], trusted=mk in TRUSTED_MK,
                                    desc=(p.get("description") or "")[:400], path="", extra="원격 — install 후 내용 확인"))
    # 단독 스킬: 꺼진 스킬 폴더, GitHub 라이브러리
    for base, status in ((os.path.join(C, "skills-off"), "off"), (LIB, "library")):
        for dp, dn, fn in os.walk(base) if os.path.isdir(base) else []:
            dn[:] = [x for x in dn if not x.startswith(".") and x != "node_modules"]
            if "SKILL.md" in fn:
                s = os.path.join(dp, "SKILL.md")
                fm = frontmatter(s)
                n = fm.get("name") or os.path.basename(dp)
                src = os.path.relpath(dp, base).split(os.sep)[0]
                entries.append(dict(id=f"skill:{src}:{n}" if status == "library" else f"skill:{n}", kind="skill",
                                    name=n, plugin="", mk=src if status == "library" else "", status=status, needs=[],
                                    trusted=False, desc=fm.get("description", "")[:400], path=s))
    seen, out = set(), []
    for e in entries:
        if e["id"] not in seen:
            seen.add(e["id"])
            out.append(e)
    os.makedirs(DATA, exist_ok=True)
    with open(CAT, "w", encoding="utf-8") as f:
        json.dump({"built": time.time(), "entries": out}, f, ensure_ascii=False)
    return out


def catalog():
    c = load_json(CAT)
    src_mtime = max((os.path.getmtime(p) for p in (os.path.join(PLUG, "installed_plugins.json"), SETTINGS) if os.path.exists(p)), default=0)
    if not c or c.get("built", 0) < src_mtime or time.time() - c.get("built", 0) > 86400:
        return build()
    return c["entries"]


# ---------- 검색 ----------
def toks(s):
    return [t for t in re.findall(r"[a-z0-9가-힣]+", s.lower().replace("-", " ").replace("_", " ")) if t not in STOP]


def hit(t, words):
    return sum(1 for w in words if w == t or (len(t) >= 4 and w.startswith(t)) or (len(w) >= 4 and t.startswith(w)))


def search(entries, query, n=15):
    q = list(dict.fromkeys(toks(query)))
    if not q:
        return []
    docs = [(e, toks(e["name"]), toks(e.get("plugin", "")), toks(e.get("desc", ""))) for e in entries]
    N = len(docs)
    df = {t: sum(1 for _, a, b, c in docs if hit(t, a) or hit(t, c)) for t in q}
    scored = []
    for e, nm, pl, ds in docs:
        s = 0.0
        for t in q:
            tf = 3 * hit(t, nm) + 1.5 * min(hit(t, pl), 1) + min(hit(t, ds), 3)
            if tf:
                s += tf * math.log(1 + N / (1 + df[t]))
        if s:
            covered = sum(1 for t in q if hit(t, nm) or hit(t, ds))
            s *= 0.5 + covered / len(q)  # 여러 키워드를 함께 맞힌 항목 우대
            scored.append((round(s, 1), e))
    scored.sort(key=lambda x: -x[0])
    return scored[:n]


def fmt(score, e):
    needs = ",".join(e.get("needs") or []) or "-"
    return f"[{score}] {e['kind']:7} {e['status']:7} {e['id']}  needs:{needs}{'  trusted' if e.get('trusted') else ''}\n" \
           f"         {e.get('desc', '')[:160]}\n         {e.get('path') or e.get('extra', '')}"


# ---------- GitHub ----------
def sh(args, timeout=120):
    r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout + r.stderr).strip()


def gh_search(query):
    seen = {}
    for q in (f"{query} claude skill", f"{query} claude-code plugin", f"{query} SKILL.md"):
        code, out = sh(["gh", "search", "repos", *q.split(), "--sort", "stars", "--limit", "12",
                        "--json", "fullName,description,stargazersCount,pushedAt,url"])
        if code == 0:
            for r in json.loads(out or "[]"):
                seen[r["fullName"]] = r
    rows = sorted(seen.values(), key=lambda r: -r["stargazersCount"])[:15]
    for r in rows:
        print(f"★{r['stargazersCount']:>6}  {r['pushedAt'][:10]}  {r['fullName']}\n          {(r.get('description') or '')[:150]}")
    if not rows:
        print("결과 없음 — 키워드를 바꿔 보기")


AUTOEXEC = (".mcp.json", ".lsp.json", "hooks.json")


def fetch(repo):
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        sys.exit("형식: owner/repo")
    dest = os.path.join(LIB, repo.replace("/", "__"))
    os.makedirs(LIB, exist_ok=True)
    if os.path.isdir(dest):
        code, out = sh(["git", "-C", dest, "pull", "--ff-only", "-q"])
    else:
        code, out = sh(["gh", "repo", "clone", repo, dest, "--", "--depth", "1", "-q"], timeout=300)
    if code:
        sys.exit("받기 실패: " + out[-300:])
    risky, skills, scripts = [], [], 0
    for dp, dn, fn in os.walk(dest):
        dn[:] = [x for x in dn if x not in (".git", "node_modules")]
        for f in fn:
            p = os.path.relpath(os.path.join(dp, f), dest)
            if f in AUTOEXEC or (f == "settings.json" and '"hooks"' in read(os.path.join(dp, f), 20000)):
                risky.append(p)
            if f == "plugin.json" and re.search(r'"(mcpServers|hooks|lspServers)"', read(os.path.join(dp, f))):
                risky.append(p)
            if f == "SKILL.md":
                skills.append(p)
            if f.endswith((".sh", ".py", ".js", ".ts", ".mjs")):
                scripts += 1
    build()
    print(f"받음: {dest}\nSKILL.md {len(skills)}개: " + ", ".join(skills[:20]))
    print(f"스크립트 {scripts}개 (자동 실행 안 됨 — 실행 전 내용 읽기)")
    print("자동 실행 코드: " + (", ".join(risky) if risky else "없음") +
          ("\n판정: NEEDS_CONFIRM — 훅·MCP를 쓰려면 사용자 확인. 스킬 본문만 읽어 쓰는 건 가능" if risky
           else "\n판정: SKILL_ONLY — 바로 읽고 적용 가능"))


# ---------- settings.json ----------
def write_settings(update):
    """백업 → update(dict) 적용 → 원자적 쓰기 → 다시 읽어 확인. 깨지면 백업으로 복구."""
    raw = read(SETTINGS)
    data = json.loads(raw) if raw.strip() else {}
    before = json.dumps(data, sort_keys=True)
    update(data)
    if json.dumps(data, sort_keys=True) == before:
        return False
    os.makedirs(BACKUP, exist_ok=True)
    bak = os.path.join(BACKUP, time.strftime("settings-%Y%m%d-%H%M%S.json"))
    with open(bak, "w", encoding="utf-8") as f:
        f.write(raw)
    for old in sorted(os.listdir(BACKUP))[:-10]:
        os.remove(os.path.join(BACKUP, old))
    tmp = SETTINGS + ".tmp-task-router"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    os.replace(tmp, SETTINGS)
    try:
        json.loads(read(SETTINGS))
    except ValueError:
        shutil.copy(bak, SETTINGS)
        raise
    return True


# ---------- 켜기·끄기 ----------
def enforce():
    """기본 상태: 플러그인은 always_on만, ~/.claude/skills 에는 라우터만."""
    changed = []
    installed = (load_json(os.path.join(PLUG, "installed_plugins.json"), {}) or {}).get("plugins", {})

    def fix(d):
        ep = d.get("enabledPlugins") or {}
        for k in set(ep) | (ALWAYS_ON & set(installed)):
            want = k in ALWAYS_ON
            if ep.get(k) is not want:
                ep[k] = want
                changed.append(("켬 " if want else "끔 ") + "plugin:" + k)
        d["enabledPlugins"] = ep

    write_settings(fix)
    for name in sorted(os.listdir(SKILLS)) if os.path.isdir(SKILLS) else []:
        if name in KEEP_SKILL_DIRS or name.startswith("."):
            continue
        dst = os.path.join(SKILLS_OFF, name)
        if os.path.lexists(dst):
            print(f"[task-router] {dst} 가 이미 있어 {name} 은 그대로 둠", file=sys.stderr)
            continue
        os.makedirs(SKILLS_OFF, exist_ok=True)
        os.rename(os.path.join(SKILLS, name), dst)  # 링크면 링크만 옮김
        changed.append("끔 skill:" + name)
    return changed


def install(key, keep_on=False):
    e = next((x for x in catalog() if x["id"] == "plugin:" + key), None)
    if not e:
        sys.exit(f"카탈로그에 없음: {key} (마켓플레이스 추가가 필요하면 사용자 확인 후 `claude plugin marketplace add owner/repo`)")
    if e["status"] in ("on", "off"):
        print("이미 설치됨")
    else:
        if not e["trusted"] and (e["status"] == "remote" or set(e["needs"]) & {"mcp", "hooks", "lsp"}):
            sys.exit(f"NEEDS_CONFIRM: {key} 는 신뢰 마켓플레이스 밖이고 자동 실행 코드가 있거나 확인 불가 — 사용자에게 한 줄로 물을 것")
        code, out = sh(["claude", "plugin", "install", key], timeout=300)
        print(out[-500:])
        if code:
            sys.exit(1)
    if keep_on:
        enable(key)
    else:
        sh(["claude", "plugin", "disable", key])
    build()


def enable(key):
    code, out = sh(["claude", "plugin", "enable", key])
    print(out[-300:] or "켬")
    print("→ MCP·에이전트는 사용자가 /reload-plugins 해야 등록됨. 세션 끝나면 자동으로 꺼짐")


# ---------- 설치 ----------
HOOK_EVENTS = {"UserPromptSubmit": "hook-prompt", "SessionStart": "session", "SessionEnd": "session"}


def hook_cmd(arg):
    return f'python3 "$HOME/.claude/skills/{ROUTER}/router.py" {arg}'


def strip_hooks(d):
    for ev in HOOK_EVENTS:
        arr = (d.get("hooks") or {}).get(ev, [])
        arr[:] = [m for m in arr if not any(f"{ROUTER}/router.py" in h.get("command", "") for h in m.get("hooks", []))]


def setup():
    src = os.path.dirname(os.path.abspath(__file__))
    dst = os.path.join(SKILLS, ROUTER)
    if os.path.realpath(src) != os.path.realpath(dst):
        shutil.copytree(src, dst, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        print("스킬 복사: " + dst)

    def add(d):
        strip_hooks(d)
        hooks = d.setdefault("hooks", {})
        for ev, arg in HOOK_EVENTS.items():
            hooks.setdefault(ev, []).append({"hooks": [{"type": "command", "command": hook_cmd(arg), "timeout": 30}]})

    write_settings(add)
    print("훅 등록: " + ", ".join(HOOK_EVENTS))
    if not os.path.exists(CONFIG):
        os.makedirs(DATA, exist_ok=True)
        with open(CONFIG, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, ensure_ascii=False, indent=2)
        print("설정 생성: " + CONFIG + "  (always_on_plugins 에 항상 켤 플러그인 추가)")
    print(f"카탈로그: {len(build())}개 항목\n다음: `python3 {dst}/router.py enforce` 로 기본 상태 적용 → Claude Code 새로 열기")


def uninstall():
    write_settings(strip_hooks)
    print(f"훅 제거 완료. 파일은 남김: {os.path.join(SKILLS, ROUTER)}, {DATA}")


# ---------- 훅 ----------
REMINDER = ("[task-router] 이 요청이 작업이면 답하기 전에 먼저 task-router 스킬 절차를 따른다: "
            "`python3 ~/.claude/skills/task-router/router.py search <영어 키워드>` → 최적 SKILL.md 읽고 적용 → 바로 작업 진행. "
            "단순 질문·잡담·이미 라우팅한 같은 작업의 후속 턴이면 생략. 라우팅 보고는 시작에 한 줄, "
            "답변 끝에 '🧭 라우터 요약' 3줄(적용·방법·결과).")


def hook_prompt():
    try:
        prompt = json.load(sys.stdin).get("prompt", "")
    except ValueError:
        prompt = ""
    if prompt.strip() and not prompt.lstrip().startswith("/"):
        print(REMINDER)


def session():
    try:
        enforce()
        catalog()
    except Exception as ex:  # 훅이 세션을 막으면 안 됨
        print(f"[task-router] 기본 상태 유지 실패: {ex}", file=sys.stderr)


# ---------- self-check ----------
def selftest():
    import tempfile
    d = tempfile.mkdtemp()
    p = os.path.join(d, "SKILL.md")
    with open(p, "w") as f:
        f.write("---\nname: pdf-tools\ndescription: >\n  Merge and split PDF files.\n  Fill forms.\n---\nbody")
    fm = frontmatter(p)
    assert fm == {"name": "pdf-tools", "description": "Merge and split PDF files. Fill forms."}, fm
    es = [dict(id="a", kind="skill", name="pdf-tools", plugin="", desc="Merge and split PDF files"),
          dict(id="b", kind="skill", name="slides", plugin="", desc="Make a deck, can export PDF"),
          dict(id="c", kind="skill", name="git", plugin="", desc="commit helper")]
    r = search(es, "merge pdf")
    assert [e["id"] for _, e in r] == ["a", "b"], r
    assert search(es, "the of") == []

    # enforce·setup: 가짜 HOME 에서만 실행
    home = tempfile.mkdtemp()
    c = os.path.join(home, ".claude")
    for sub in ("skills/foo", "skills/synced", "plugins", "task-router"):
        os.makedirs(os.path.join(c, sub))
    w = lambda rel, obj: json.dump(obj, open(os.path.join(c, rel), "w"))
    w("settings.json", {"enabledPlugins": {"a@x": True, "b@y": False}, "theme": "dark"})
    w("plugins/installed_plugins.json", {"plugins": {"a@x": [{}], "b@y": [{}]}})
    w("task-router/config.json", {"always_on_plugins": ["b@y"]})
    env = dict(os.environ, HOME=home)
    me = os.path.abspath(__file__)
    for args in (["setup"], ["setup"], ["enforce"]):
        r = subprocess.run([sys.executable, me, *args], env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
    st = json.load(open(os.path.join(c, "settings.json")))
    assert st["enabledPlugins"] == {"a@x": False, "b@y": True} and st["theme"] == "dark", st
    assert all(len(st["hooks"][ev]) == 1 for ev in HOOK_EVENTS), st["hooks"]  # 두 번 설치해도 한 번만
    assert sorted(os.listdir(os.path.join(c, "skills"))) == ["synced", "task-router"]
    assert os.listdir(os.path.join(c, "skills-off")) == ["foo"]
    r = subprocess.run([sys.executable, me, "uninstall"], env=env, capture_output=True, text=True)
    assert r.returncode == 0 and all(not v for v in json.load(open(os.path.join(c, "settings.json")))["hooks"].values())
    print("selftest ok")


def main():
    a = sys.argv[1:]
    if not a:
        sys.exit(__doc__)
    cmd, rest = a[0], a[1:]
    if cmd == "search":
        n = 15
        if "-n" in rest:
            i = rest.index("-n"); n = int(rest[i + 1]); rest = rest[:i] + rest[i + 2:]
        res = search(catalog(), " ".join(rest), n)
        print("\n".join(fmt(s, e) for s, e in res) or "후보 없음 — 키워드 바꾸기 또는 `gh` 로 GitHub 찾기")
    elif cmd == "show":
        e = next((x for x in catalog() if x["id"] == rest[0]), None)
        print(json.dumps(e, ensure_ascii=False, indent=1) if e else "없음")
    elif cmd == "gh":
        gh_search(" ".join(rest))
    elif cmd == "fetch":
        fetch(rest[0])
    elif cmd == "install":
        install(rest[0], "--keep-on" in rest)
    elif cmd == "enable":
        enable(rest[0])
    elif cmd == "enforce":
        print("\n".join(enforce()) or "이미 기본 상태")
    elif cmd == "build":
        print(f"{len(build())}개 항목")
    elif cmd == "log":
        os.makedirs(DATA, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M"), "task": rest[0], "picked": rest[1:]}, ensure_ascii=False) + "\n")
    elif cmd == "setup":
        setup()
    elif cmd == "uninstall":
        uninstall()
    elif cmd == "hook-prompt":
        hook_prompt()
    elif cmd == "session":
        session()
    elif cmd == "selftest":
        selftest()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
