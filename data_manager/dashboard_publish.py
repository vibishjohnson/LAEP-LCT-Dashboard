"""
Monthly publication of a checked dashboard build to the live site (approved by user 2026-12-18): the public GitHub repository
UKPN-DSO/LCT-tracker-dashboard, served by GitHub Pages. index.html = the latest page; archive/LCT_Dashboard_<YYYY-MM-DD>.html = one
copy per update (never overwritten with different content); CHANGELOG.md = one line per update. Every update is a pull request that
the user merges in GitHub: this module pushes a branch publish/<YYYY-MM-DD> and prints the pull-request link. It never pushes to
main, except the one-time bootstrap of the EMPTY repository (README, GitHub Pages workflow, .nojekyll, placeholder index.html).

  python -m data_manager.dashboard_publish --build review_build/<folder> [--repo-dir <path>] [--remote <url>] [--dry-run]
  python -m data_manager.dashboard_publish --bootstrap [--repo-dir <path>] [--remote <url>] [--dry-run]
  python -m data_manager.dashboard_publish --stage-bootstrap <folder>      (writes the bootstrap files to <folder> for review; no git)

Before anything is prepared the build is validated: build_manifest.json output SHA-256 = the page; data QA results present and all
passed (including the publication-safety check); browser-test results present and all passed; the publication-safety scan
(review_data_qa.publication_safety) and the visible-text denylist (review_build.deny_hits) re-run on the page itself.
The publish working copy (default <LCT_MCS_WORKSPACE or lct_sources>/publish/LCT-tracker-dashboard, git-ignored) is a separate git
repository; the remote is used by explicit URL (no remote is configured). Nothing here touches the repository-root dashboard.html,
project/output_processed/**, candidates, pins or the release switch. Credentials are handled by git's own credential helper; remote
URLs with embedded credentials are refused and no credential is ever printed or logged. Actions are logged (JSON lines) in
<publish folder>/publish_log.jsonl.
"""
import datetime as dt
import hashlib
import html as H
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_REMOTE = "https://github.com/UKPN-DSO/LCT-tracker-dashboard.git"
DEFAULT_SLUG = "UKPN-DSO/LCT-tracker-dashboard"
SITE_URL = "https://ukpn-dso.github.io/LCT-tracker-dashboard/"
SITE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard_site")
BOOTSTRAP_FILES = ("README.md", ".github/workflows/pages.yml", ".nojekyll", "index.html")
TRAILER = "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>"
PAGE_RE = re.compile(r"^LCT_Dashboard_(\d{4}-\d{2}-\d{2})\.html$")
BRANCH_PREFIX = "publish/"
CHANGELOG = "CHANGELOG.md"
CHANGELOG_HEAD = ("# Changelog\n\nMonthly updates of the LCT tracker dashboard, newest first. Each update is also kept in the "
                  "archive folder.\n\n")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
GITHUB_RE = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")
JOB_RESULT_PREFIX = "PUBLISH_RESULT "


class PublishError(Exception):
    """Refused (validation, safety, remote state). The message is shown to the operator; it carries no credentials."""


# ------------------------------------------------------------------ helpers
def _sha(b):
    return hashlib.sha256(b).hexdigest()


def long_date(iso):
    """'2026-12-18' -> '18 December 2026'."""
    d = dt.date.fromisoformat(iso)
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def default_repo_dir():
    ws = os.environ.get("LCT_MCS_WORKSPACE") or os.path.join(REPO, "lct_sources")
    return os.path.join(ws, "publish", "LCT-tracker-dashboard")


def check_remote(url):
    """A GitHub HTTPS URL without credentials, or an existing local repository folder (tests). Anything else is refused."""
    if not url:
        raise PublishError("no remote URL")
    if GITHUB_RE.match(url):
        return url
    if re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I) or "@" in url:
        raise PublishError("remote must be https://github.com/<owner>/<repository>(.git) without credentials in the URL")
    if os.path.isdir(url):
        return url
    raise PublishError("remote is neither a GitHub HTTPS URL nor an existing local repository")


def pr_link(remote, branch):
    m = GITHUB_RE.match(remote or "")
    slug = f"{m.group(1)}/{m.group(2)}" if m else DEFAULT_SLUG
    return f"https://github.com/{slug}/compare/main...{branch}?expand=1"


def _identity():
    """Commit identity for the publish copy: LCT_PUBLISH_GIT_NAME / LCT_PUBLISH_GIT_EMAIL, else the project repository's git config
    (so a background job commits as the same person); None when neither is set (git's own configuration then applies)."""
    out = []
    for key, env in (("user.name", "LCT_PUBLISH_GIT_NAME"), ("user.email", "LCT_PUBLISH_GIT_EMAIL")):
        v = os.environ.get(env)
        if not v:
            p = subprocess.run(["git", "-C", REPO, "config", "--get", key], capture_output=True, text=True)
            v = p.stdout.strip() if p.returncode == 0 else ""
        if v:
            out += ["-c", f"{key}={v}"]
    return out


def _git(repo_dir, *args, binary=False, check=True):
    """git in the publish copy only. Line endings are never converted (the published bytes are the built bytes); prompts are off."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    p = subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.safecrlf=false", "-C", repo_dir, *args],
                       capture_output=True, env=env, **({} if binary else {"text": True, "encoding": "utf-8", "errors": "replace"}))
    if check and p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace") if binary else p.stderr
        raise PublishError(f"git {args[0]} failed: {err.strip()[-600:]}")
    return p.stdout if binary else (p.stdout or "")


def _log(repo_dir, rec):
    os.makedirs(os.path.dirname(os.path.abspath(repo_dir)), exist_ok=True)
    rec = {"at_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **rec}
    with open(os.path.join(os.path.dirname(os.path.abspath(repo_dir)), "publish_log.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


# ------------------------------------------------------------------ 1. validation of the build
def static_text(page):
    """Viewer-visible static text of the page (outside scripts / styles, plus title / placeholder / alt / aria-label attributes)."""
    body = re.sub(r"<script\b.*?</script>|<style\b.*?</style>|<!--.*?-->", " ", page, flags=re.S | re.I)
    attrs = re.findall(r'\b(?:title|placeholder|alt|aria-label)="([^"]*)"', body)
    return H.unescape(re.sub(r"<[^>]+>", " ", body)) + "\n" + "\n".join(H.unescape(a) for a in attrs)


def _strings(o):
    if isinstance(o, str):
        yield o
    elif isinstance(o, dict):
        for v in o.values():
            yield from _strings(v)
    elif isinstance(o, list):
        for v in o:
            yield from _strings(v)


def header_line(page, pid):
    m = re.search(r'id="%s">(.*?)</p>' % pid, page, re.S)
    return H.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""


def validate(build_dir):
    """The publication facts of a build, or PublishError listing every problem found."""
    from data_manager import review_build as RB
    from data_manager import review_data_qa as QA
    build_dir = os.path.abspath(build_dir)
    problems = []
    try:
        bm = json.load(open(os.path.join(build_dir, "build_manifest.json"), encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise PublishError(f"build {os.path.basename(build_dir)}: build_manifest.json missing or unreadable ({type(e).__name__})")
    out = bm.get("output") or {}
    name = out.get("file") or ""
    m = PAGE_RE.match(name)
    page_path = os.path.join(build_dir, name) if name else ""
    if not m:
        problems.append(f"page file name {name!r} is not LCT_Dashboard_<YYYY-MM-DD>.html")
    if not name or not os.path.isfile(page_path):
        raise PublishError("; ".join(problems + [f"page {name or '(none)'} not found in the build folder"]))
    data = open(page_path, "rb").read()
    if _sha(data) != out.get("sha256"):
        problems.append("page SHA-256 does not match build_manifest.json (the page changed after the build)")
    qp = os.path.join(build_dir, "data_qa_results.json")
    if not os.path.exists(qp):
        problems.append("data QA results missing (data_qa_results.json)")
    else:
        checks = (json.load(open(qp, encoding="utf-8")) or {}).get("checks") or []
        failed = [c.get("check", "?") for c in checks if not c.get("passed")]
        if not checks:
            problems.append("data QA results contain no checks")
        if failed:
            problems.append(f"data QA: {len(failed)} check(s) failed: " + "; ".join(f[:120] for f in failed[:5]))
        if not any(str(c.get("check", "")).startswith("Publication safety") for c in checks):
            problems.append("data QA predates the publication-safety check: re-run python -m data_manager.review_data_qa on the build")
    bp = os.path.join(build_dir, "browser_test", "browser_test_results.json")
    if not os.path.exists(bp):
        problems.append("browser test results missing (browser_test/browser_test_results.json)")
    else:
        bt = json.load(open(bp, encoding="utf-8")) or {}
        checks = (bt.get("selftest") or {}).get("checks") or []
        failed = [c.get("check", "?") for c in checks if not c.get("passed")]
        if not checks:
            problems.append("browser test results contain no checks")
        if failed:
            problems.append(f"browser test: {len(failed)} check(s) failed: " + "; ".join(f[:120] for f in failed[:5]))
        if bt.get("exceptions"):
            problems.append(f"browser test recorded {len(bt['exceptions'])} page exception(s)")
    page = data.decode("utf-8", "replace")
    safety = QA.publication_safety(page)
    if safety["hits"]:
        problems.append("publication-safety scan: " + "; ".join(f"{h['where']}: {h['pattern']} x{h['count']}" for h in safety["hits"][:8]))
    meta = QA._embedded_block(page, "__REVIEW_META")
    viewer = []
    if meta:
        mo = meta[2]
        viewer = [mo.get("text"), mo.get("provisional_text"), mo.get("header"), (mo.get("ev_exclusion") or {}).get("display_note")]
    hits = RB.deny_hits(static_text(page) + "\n" + "\n".join(s for v in viewer for s in _strings(v)))
    if hits:
        problems.append("denylist: " + "; ".join(f"{t}: …{c}…" for t, c in hits[:6]))
    latest = header_line(page, "lctLatest")
    if not latest.startswith("Latest data:"):
        problems.append("page header has no 'Latest data' line")
    if problems:
        raise PublishError(f"build {os.path.basename(build_dir)} refused: " + " | ".join(problems))
    return {"build": os.path.basename(build_dir), "page": page_path, "file": name, "date": m.group(1), "sha256": out["sha256"],
            "bytes": len(data), "latest": latest[len("Latest data:"):].strip(), "updated": header_line(page, "lctUpdated"),
            "safety_blocks": safety["blocks"]}


# ------------------------------------------------------------------ 2. publish working copy
def ensure_repo(repo_dir):
    """The publish copy: its own git repository at repo_dir (created when missing), never the project repository or a folder of it
    that git would resolve to the project repository."""
    repo_dir = os.path.abspath(repo_dir)
    if os.path.normcase(repo_dir) == os.path.normcase(os.path.abspath(REPO)):
        raise PublishError("the publish working copy cannot be the project repository")
    try:
        rel = os.path.relpath(repo_dir, REPO)
    except ValueError:                                                 # another drive
        rel = ".."
    if not rel.startswith("..") and not os.path.isabs(rel):          # inside the project tree: must be git-ignored there
        probe = os.path.join(rel, "index.html").replace("\\", "/")
        if subprocess.run(["git", "-C", REPO, "check-ignore", "-q", probe], capture_output=True).returncode != 0:
            raise PublishError("the publish working copy is inside the project repository but not git-ignored")
    os.makedirs(repo_dir, exist_ok=True)
    parent = os.path.dirname(repo_dir)
    if not os.path.exists(os.path.join(parent, ".gitignore")) and os.path.basename(parent) == "publish":
        with open(os.path.join(parent, ".gitignore"), "w", encoding="utf-8") as f:
            f.write("# dashboard publish working copy and log: not committed to the project repository\n*\n")
    if not os.path.isdir(os.path.join(repo_dir, ".git")):
        _git(repo_dir, "init", "-q")
    top = _git(repo_dir, "rev-parse", "--show-toplevel").strip()
    if os.path.normcase(os.path.realpath(top)) != os.path.normcase(os.path.realpath(repo_dir)):
        raise PublishError("the publish working copy does not resolve to its own git repository")
    return repo_dir


def remote_refs(repo_dir, url):
    out = _git(repo_dir, "ls-remote", url)
    return {ln.split("\t", 1)[1]: ln.split("\t", 1)[0] for ln in out.splitlines() if "\t" in ln}


def _push(repo_dir, url, refspec, bootstrap=False):
    """The only push in this module: never forced; destination publish/<date>, or main for the one-time bootstrap only."""
    src, _, dst = refspec.partition(":")
    if src.startswith("+") or not dst.startswith("refs/heads/"):
        raise PublishError(f"refused push refspec {refspec}")
    if dst == "refs/heads/main" and not bootstrap:
        raise PublishError("publishing never pushes to main: open the pull request and merge it in GitHub")
    if dst != "refs/heads/main" and not dst.startswith("refs/heads/" + BRANCH_PREFIX):
        raise PublishError(f"refused push destination {dst}")
    if bootstrap and dst != "refs/heads/main":
        raise PublishError("the bootstrap pushes main only")
    return _git(repo_dir, "push", "--porcelain", url, refspec)


def _commit(repo_dir, subject, paths):
    msg = f"{subject}\n\n{TRAILER}\n"
    fd, mp = tempfile.mkstemp(prefix="publish-msg-", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(msg)
        _git(repo_dir, "add", "--", *paths)
        _git(repo_dir, *_identity(), "-c", "i18n.commitEncoding=utf-8", "commit", "-q", "-F", mp)
    finally:
        os.remove(mp)
    return _git(repo_dir, "rev-parse", "HEAD").strip()


def _blob(repo_dir, rev, path):
    return _git(repo_dir, "show", f"{rev}:{path}", binary=True)


def changelog_line(date, latest, build):
    """One CHANGELOG.md line (build folder name only: no paths or ids)."""
    return f"- {long_date(date)} \u2013 Latest data: {latest} (build {build})"


def changelog_text(old, line):
    """CHANGELOG.md with this update's line inserted above the previous ones (newest first)."""
    line += "\n"
    if not old:
        return CHANGELOG_HEAD + line
    lines = old.splitlines(keepends=True)
    i = next((k for k, ln in enumerate(lines) if ln.startswith("- ")), len(lines))
    if i == len(lines) and lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    return "".join(lines[:i] + [line] + lines[i:])


def publish(build_dir, repo_dir=None, remote=DEFAULT_REMOTE, dry_run=False):
    """Validate the build, prepare branch publish/<date> from the remote main (index.html, archive copy, CHANGELOG line), commit,
    push the branch by URL and return the result (with the pull-request link). dry_run: validate, fetch the remote main and plan;
    no site files written, no commit, no push."""
    repo_dir = os.path.abspath(repo_dir or default_repo_dir())
    rec = {"action": "publish", "build": os.path.basename(os.path.abspath(build_dir)), "dry_run": bool(dry_run)}
    try:
        info = validate(build_dir)
        check_remote(remote)
        date = info["date"]
        branch = BRANCH_PREFIX + date
        archive = f"archive/LCT_Dashboard_{date}.html"
        rec.update(date=date, branch=branch, sha256=info["sha256"])
        ensure_repo(repo_dir)
        refs = remote_refs(repo_dir, remote)
        if "refs/heads/main" not in refs:
            raise PublishError("the live repository has no main branch: run the one-time bootstrap first (--bootstrap)")
        if f"refs/heads/{branch}" in refs:
            raise PublishError(f"branch {branch} already exists on the live repository: merge or delete its pull request first")
        _git(repo_dir, "fetch", "-q", "--no-tags", remote, "+refs/heads/main:refs/remotes/live/main")
        main_sha = _git(repo_dir, "rev-parse", "refs/remotes/live/main").strip()
        listed = set(_git(repo_dir, "ls-tree", "-r", "--name-only", main_sha).splitlines())
        html = open(info["page"], "rb").read()
        if archive in listed and _blob(repo_dir, main_sha, archive) != html:
            raise PublishError(f"{archive} already exists on the live site with different content; archive files are never overwritten")
        if archive in listed and "index.html" in listed and _blob(repo_dir, main_sha, "index.html") == html:
            raise PublishError("this build is already the live page (index.html and its archive copy are identical)")
        old_log = _blob(repo_dir, main_sha, CHANGELOG).decode("utf-8") if CHANGELOG in listed else ""
        line = changelog_line(date, info["latest"], info["build"])
        new_log = changelog_text(old_log, line)
        link = pr_link(remote, branch)
        plan = {"branch": branch, "base": main_sha, "files": ["index.html", archive, CHANGELOG], "changelog_line": line, "pr_link": link,
                "page_sha256": info["sha256"], "latest": info["latest"]}
        if dry_run:
            rec.update(ok=True, pushed=False, plan=plan)
            return {"ok": True, "dry_run": True, **plan}
        _git(repo_dir, "checkout", "-q", "-f", "-B", branch, main_sha)
        _git(repo_dir, "clean", "-q", "-fdx")
        os.makedirs(os.path.join(repo_dir, "archive"), exist_ok=True)
        for rel, b in (("index.html", html), (archive, html), (CHANGELOG, new_log.encode("utf-8"))):
            with open(os.path.join(repo_dir, *rel.split("/")), "wb") as f:
                f.write(b)
        commit = _commit(repo_dir, f"Publish dashboard update {long_date(date)}", ["index.html", archive, CHANGELOG])
        changed = set(_git(repo_dir, "diff", "--name-only", main_sha, commit).splitlines())
        if not changed <= {"index.html", archive, CHANGELOG} or _blob(repo_dir, commit, "index.html") != html or _blob(repo_dir, commit, archive) != html:
            raise PublishError(f"the prepared commit is not exactly index.html, {archive} and {CHANGELOG} with the built page bytes")
        rec.update(commit=commit)
        _push(repo_dir, remote, f"HEAD:refs/heads/{branch}")
        rec.update(ok=True, pushed=True, pr_link=link)
        return {"ok": True, "dry_run": False, "commit": commit, **plan}
    except PublishError as e:
        rec.update(ok=False, error=str(e))
        raise
    finally:
        try:
            _log(repo_dir, rec)
        except OSError:
            pass


# ------------------------------------------------------------------ one-time bootstrap of the empty live repository
def stage_bootstrap(dest):
    """Copy the bootstrap files (data_manager/dashboard_site) to dest for review. Returns {relative path: SHA-256}."""
    out = {}
    for rel in BOOTSTRAP_FILES:
        src = os.path.join(SITE_DIR, *rel.split("/"))
        dst = os.path.join(dest, *rel.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
        out[rel] = _sha(open(dst, "rb").read())
    return out


def bootstrap(repo_dir=None, remote=DEFAULT_REMOTE, dry_run=False):
    """Initial commit of the EMPTY live repository (README, .github/workflows/pages.yml, .nojekyll, placeholder index.html) pushed
    to main once. Refused when the remote has any ref."""
    repo_dir = os.path.abspath(repo_dir or default_repo_dir())
    rec = {"action": "bootstrap", "dry_run": bool(dry_run)}
    try:
        check_remote(remote)
        ensure_repo(repo_dir)
        if remote_refs(repo_dir, remote):
            raise PublishError("the live repository is not empty: the bootstrap only runs on an empty repository (nothing pushed)")
        _git(repo_dir, "symbolic-ref", "HEAD", "refs/heads/bootstrap-main")
        _git(repo_dir, "rm", "-r", "-q", "--cached", "--ignore-unmatch", ".")
        _git(repo_dir, "clean", "-q", "-fdx")
        files = stage_bootstrap(repo_dir)
        commit = _commit(repo_dir, "Initial site: README, GitHub Pages workflow and placeholder page", list(BOOTSTRAP_FILES))
        tree = set(_git(repo_dir, "ls-tree", "-r", "--name-only", commit).splitlines())
        if tree != set(BOOTSTRAP_FILES) or _git(repo_dir, "rev-list", "--count", commit).strip() != "1":
            raise PublishError(f"bootstrap commit is not exactly the bootstrap files: {sorted(tree)}")
        rec.update(commit=commit, files=files)
        if dry_run:
            rec.update(ok=True, pushed=False)
            return {"ok": True, "dry_run": True, "commit": commit, "files": files}
        if remote_refs(repo_dir, remote):                     # re-checked immediately before the only push to main
            raise PublishError("the live repository is no longer empty: bootstrap not pushed")
        _push(repo_dir, remote, "HEAD:refs/heads/main", bootstrap=True)
        rec.update(ok=True, pushed=True)
        return {"ok": True, "dry_run": False, "commit": commit, "files": files, "site": SITE_URL}
    except PublishError as e:
        rec.update(ok=False, error=str(e))
        raise
    finally:
        try:
            _log(repo_dir, rec)
        except OSError:
            pass


# ------------------------------------------------------------------ CLI
def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Publish a checked dashboard build to the live site as a pull-request branch")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--build", help="review_build/<folder> to publish")
    g.add_argument("--bootstrap", action="store_true", help="one-time initial commit of the EMPTY live repository (pushes main once)")
    g.add_argument("--stage-bootstrap", metavar="FOLDER", help="write the bootstrap files to FOLDER for review (no git)")
    ap.add_argument("--repo-dir", default=None, help="publish working copy (default <workspace>/publish/LCT-tracker-dashboard)")
    ap.add_argument("--remote", default=DEFAULT_REMOTE, help=f"live repository URL (default {DEFAULT_REMOTE})")
    ap.add_argument("--dry-run", action="store_true", help="validate and plan; no commit (publish) / no push (bootstrap)")
    a = ap.parse_args(argv)
    try:
        if a.stage_bootstrap:
            res = {"ok": True, "staged": stage_bootstrap(a.stage_bootstrap)}
        elif a.bootstrap:
            res = bootstrap(a.repo_dir, a.remote, a.dry_run)
        else:
            res = publish(a.build, a.repo_dir, a.remote, a.dry_run)
    except PublishError as e:
        print(f"refused: {e}", file=sys.stderr)
        print(JOB_RESULT_PREFIX + json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 2
    if res.get("pr_link") and not res.get("dry_run"):
        print(f"Branch {res['branch']} pushed. Open the pull request: {res['pr_link']}")
    print(JOB_RESULT_PREFIX + json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
