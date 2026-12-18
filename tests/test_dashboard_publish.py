"""Publishing a checked dashboard build to the live site (data_manager.dashboard_publish; approved by user 2026-12-18): validation
refusals, the one-time bootstrap of an empty repository, branch / commit / push of publish/<date> to a temporary bare repository used as
the remote, archive never overwritten, CHANGELOG line, never a push to main, pull-request link, and the /data-status publish route.
No network: the "remote" is a local bare repository; nothing here touches the project repository's git state or dashboard.html."""
import base64
import gzip
import hashlib
import json
import os
import subprocess

import pytest

from data_manager import dashboard_publish as DP

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATE = "2026-12-18"
LATEST = "heat pumps and solar PV to October 2026 · Electric vehicles to June 2026"


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    for k, v in (("GIT_AUTHOR_NAME", "Test"), ("GIT_AUTHOR_EMAIL", "test@example.org"), ("GIT_COMMITTER_NAME", "Test"),
                 ("GIT_COMMITTER_EMAIL", "test@example.org"), ("LCT_PUBLISH_GIT_NAME", "Test"), ("LCT_PUBLISH_GIT_EMAIL", "test@example.org")):
        monkeypatch.setenv(k, v)


def git(*args, cwd=None, binary=False):
    p = subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=cwd, capture_output=True, check=True,
                       **({} if binary else {"text": True}))
    return p.stdout


def page_html(date=DATE, latest=LATEST, data_extra=None, body_extra=""):
    files = {"project/output_processed/integration/metadata.json": b'{"latest_actual_period": "2026-06"}',
             "project/output_processed/integration/ev_actuals_dno.csv": b"period,DNO,EV_Type,install_count\r\n2026-06,EPN,BEV,10.5\r\n"}
    files.update(data_extra or {})
    emb = {k: base64.b64encode(gzip.compress(v, 9, mtime=0)).decode("ascii") for k, v in files.items()}
    d = DP.long_date(date)
    return (f"<!DOCTYPE html>\r\n<html><head><title>LAEP Low Carbon Technology Dashboard</title>\r\n<script>\n"
            f"const __REVIEW_DATA = {json.dumps(emb)};\nconst __REVIEW_X = {json.dumps({'acc': {}})};\n"
            f"const __REVIEW_META = {json.dumps({'header': {'title': 'LAEP Low Carbon Technology Dashboard', 'updated': d, 'latest': latest}})};\n"
            f"</script></head>\r\n<body><header><h1>LAEP Low Carbon Technology Dashboard</h1>\r\n"
            f'<p class="subtitle lct-updated" id="lctUpdated">Updated {d}</p>\r\n'
            f'<p class="subtitle lct-latest" id="lctLatest">Latest data: {latest}</p></header>{body_extra}</body></html>\r\n').encode("utf-8")


def make_build(root, name="dm_20261218T093011Z", date=DATE, html=None, qa=True, browser=True, safety_check=True, sha=None):
    d = os.path.join(root, "review_build", name)
    os.makedirs(os.path.join(d, "browser_test"), exist_ok=True)
    html = html if html is not None else page_html(date)
    fn = f"LCT_Dashboard_{date}.html"
    open(os.path.join(d, fn), "wb").write(html)
    json.dump({"output": {"file": fn, "sha256": sha or hashlib.sha256(html).hexdigest(), "bytes": len(html)}},
              open(os.path.join(d, "build_manifest.json"), "w", encoding="utf-8"))
    checks = [{"check": "EV forecast files unchanged", "passed": True}, {"check": "Heat Pump totals", "passed": qa}]
    if safety_check:
        checks.append({"check": "Publication safety (Sentinel PUB-1): every embedded block ...", "passed": True})
    json.dump({"checks": checks}, open(os.path.join(d, "data_qa_results.json"), "w", encoding="utf-8"))
    json.dump({"selftest": {"checks": [{"check": "A", "passed": True}, {"check": "B", "passed": browser}]}, "exceptions": []},
              open(os.path.join(d, "browser_test", "browser_test_results.json"), "w", encoding="utf-8"))
    return d


@pytest.fixture
def env(tmp_path):
    remote = str(tmp_path / "remote.git")
    git("init", "--bare", "-q", remote)
    return {"root": str(tmp_path), "remote": remote, "work": str(tmp_path / "ws" / "publish" / "LCT-tracker-dashboard")}


@pytest.fixture
def booted(env):
    r = DP.bootstrap(env["work"], env["remote"])
    assert r["ok"] and not r["dry_run"]
    return env


def remote_refs(env):
    out = git("--git-dir", env["remote"], "for-each-ref", "--format=%(refname) %(objectname)")
    return dict(ln.split(" ") for ln in out.splitlines())


def show(env, rev, path, binary=True):
    return git("--git-dir", env["remote"], "show", f"{rev}:{path}", binary=binary)


# ------------------------------------------------------------------ validation refusals
def test_valid_build_passes_validation(env):
    info = DP.validate(make_build(env["root"]))
    assert info["date"] == DATE and info["latest"] == LATEST and info["updated"] == "Updated 18 December 2026"
    assert info["build"] == "dm_20261218T093011Z" and info["safety_blocks"] == 4


@pytest.mark.parametrize("kw,match", [({"qa": False}, "data QA: 1 check"), ({"browser": False}, "browser test: 1 check"),
                                       ({"sha": "0" * 64}, "SHA-256 does not match"), ({"safety_check": False}, "predates the publication-safety")])
def test_validation_refuses_failed_or_changed_builds(env, kw, match):
    with pytest.raises(DP.PublishError, match=match):
        DP.validate(make_build(env["root"], **kw))


def test_validation_refuses_missing_results(env):
    d = make_build(env["root"])
    os.remove(os.path.join(d, "browser_test", "browser_test_results.json"))
    os.remove(os.path.join(d, "data_qa_results.json"))
    with pytest.raises(DP.PublishError, match="data QA results missing.*browser test results missing"):
        DP.validate(d)


def test_validation_refuses_an_unsafe_page(env):
    meta = {"project/output_processed/integration/hp_metadata.json": json.dumps({"dfes_workbook": "C:\\Users\\someone\\x.xlsx"}).encode()}
    with pytest.raises(DP.PublishError, match="publication-safety scan: .*hp_metadata.json: absolute path"):
        DP.validate(make_build(env["root"], html=page_html(data_extra=meta)))
    with pytest.raises(DP.PublishError, match="internal id"):
        DP.validate(make_build(env["root"], html=page_html(data_extra={"x.json": b'{"note": "MCSC-2024-04-2026-10-754"}'})))


def test_validation_refuses_denylist_wording(env):
    with pytest.raises(DP.PublishError, match="denylist: candidate"):
        DP.validate(make_build(env["root"], html=page_html(body_extra="<p>Built from the newest candidate</p>")))


def test_refused_build_pushes_nothing(booted):
    before = remote_refs(booted)
    with pytest.raises(DP.PublishError):
        DP.publish(make_build(booted["root"], qa=False), booted["work"], booted["remote"])
    assert remote_refs(booted) == before


# ------------------------------------------------------------------ bootstrap (one-time push to main of an EMPTY repository)
def test_bootstrap_pushes_exactly_the_site_files_to_main_once(booted):
    refs = remote_refs(booted)
    assert set(refs) == {"refs/heads/main"}
    files = set(git("--git-dir", booted["remote"], "ls-tree", "-r", "--name-only", "main").splitlines())
    assert files == set(DP.BOOTSTRAP_FILES)
    assert git("--git-dir", booted["remote"], "rev-list", "--count", "main").strip() == "1"
    assert b"Dashboard coming soon" in show(booted, "main", "index.html")
    wf = show(booted, "main", ".github/workflows/pages.yml").decode()
    for s in ("actions/configure-pages", "actions/upload-pages-artifact", "path: '.'", "actions/deploy-pages", "workflow_dispatch",
              "pages: write", "id-token: write", "concurrency:", "branches: [main]"):
        assert s in wf
    msg = git("--git-dir", booted["remote"], "log", "-1", "--format=%B", "main")
    assert DP.TRAILER in msg
    with pytest.raises(DP.PublishError, match="not empty"):                     # never a second time
        DP.bootstrap(booted["work"], booted["remote"])
    assert remote_refs(booted) == refs


def test_bootstrap_readme_is_plain_and_has_no_internal_details():
    readme = open(os.path.join(DP.SITE_DIR, "README.md"), encoding="utf-8").read()
    for s in ("Electric vehicles", "Heat pumps", "Solar PV", "EV chargers", "DFES 2026", "Holistic Transition", "ED3 sensitivity",
              "vehicle licensing statistics", "SMMT", "MCS", "connection notifications", "ZapMap", "monthly", "archive/", "UK Power Networks DSO"):
        assert s in readme, s
    from data_manager import review_data_qa as QA
    import re
    for label, rx, flags, _ in QA.SAFETY_PATTERNS:
        assert not re.search(rx, readme, flags), label
    assert not os.path.exists(os.path.join(DP.SITE_DIR, "LICENSE"))


def test_stage_bootstrap_writes_the_files(tmp_path):
    got = DP.stage_bootstrap(str(tmp_path / "stage"))
    assert set(got) == set(DP.BOOTSTRAP_FILES) and (tmp_path / "stage" / ".nojekyll").exists()


# ------------------------------------------------------------------ publish branch
def test_publish_pushes_a_branch_with_index_archive_and_changelog_and_never_main(booted):
    main_before = remote_refs(booted)["refs/heads/main"]
    d = make_build(booted["root"])
    r = DP.publish(d, booted["work"], booted["remote"])
    branch = f"publish/{DATE}"
    refs = remote_refs(booted)
    assert refs["refs/heads/main"] == main_before                                # main unchanged
    assert refs[f"refs/heads/{branch}"] == r["commit"]
    html = open(os.path.join(d, f"LCT_Dashboard_{DATE}.html"), "rb").read()
    assert show(booted, branch, "index.html") == html                             # exact bytes (CRLF kept)
    assert show(booted, branch, f"archive/LCT_Dashboard_{DATE}.html") == html
    log = show(booted, branch, "CHANGELOG.md").decode()
    assert log.startswith("# Changelog") and f"- 18 December 2026 \u2013 Latest data: {LATEST} (build dm_20261218T093011Z)\n" in log
    assert "\\" not in log and "MCSC-" not in log
    changed = set(git("--git-dir", booted["remote"], "diff", "--name-only", "main", branch).splitlines())
    assert changed == {"index.html", f"archive/LCT_Dashboard_{DATE}.html", "CHANGELOG.md"}
    msg = git("--git-dir", booted["remote"], "log", "-1", "--format=%B", branch)
    assert msg.startswith("Publish dashboard update 18 December 2026\n") and DP.TRAILER in msg
    assert r["pr_link"] == f"https://github.com/UKPN-DSO/LCT-tracker-dashboard/compare/main...{branch}?expand=1"
    logged = [json.loads(ln) for ln in open(os.path.join(os.path.dirname(booted["work"]), "publish_log.jsonl"), encoding="utf-8")]
    assert logged[-1]["action"] == "publish" and logged[-1]["ok"] and logged[-1]["pushed"] and logged[-1]["branch"] == branch


def test_existing_branch_is_refused(booted):
    DP.publish(make_build(booted["root"]), booted["work"], booted["remote"])
    with pytest.raises(DP.PublishError, match="already exists"):
        DP.publish(make_build(booted["root"], name="dm_20261218T120000Z"), booted["work"], booted["remote"])


def _merge_to_main(env, branch):
    """Simulates merging the pull request in GitHub (a fast-forward of main in the bare remote)."""
    sha = remote_refs(env)[f"refs/heads/{branch}"]
    git("--git-dir", env["remote"], "update-ref", "refs/heads/main", sha)
    git("--git-dir", env["remote"], "update-ref", "-d", f"refs/heads/{branch}")


def test_archive_is_never_overwritten_with_different_content(booted):
    DP.publish(make_build(booted["root"]), booted["work"], booted["remote"])
    _merge_to_main(booted, f"publish/{DATE}")
    before = remote_refs(booted)
    other = make_build(booted["root"], name="dm_20261218T150000Z", html=page_html(latest="heat pumps to November 2026"))
    with pytest.raises(DP.PublishError, match="never overwritten"):
        DP.publish(other, booted["work"], booted["remote"])
    assert remote_refs(booted) == before
    same = make_build(booted["root"], name="dm_20261218T160000Z")                   # identical page: already live
    with pytest.raises(DP.PublishError, match="already the live page"):
        DP.publish(same, booted["work"], booted["remote"])


def test_next_month_adds_a_changelog_line_above_and_keeps_the_archive(booted):
    DP.publish(make_build(booted["root"]), booted["work"], booted["remote"])
    _merge_to_main(booted, f"publish/{DATE}")
    nxt = make_build(booted["root"], name="dm_20270118T090000Z", date="2027-01-18", html=page_html("2027-01-18", latest="heat pumps to November 2026"))
    DP.publish(nxt, booted["work"], booted["remote"])
    b = "publish/2027-01-18"
    files = set(git("--git-dir", booted["remote"], "ls-tree", "-r", "--name-only", b).splitlines())
    assert {f"archive/LCT_Dashboard_{DATE}.html", "archive/LCT_Dashboard_2027-01-18.html", "index.html", "CHANGELOG.md"} <= files
    lines = [ln for ln in show(booted, b, "CHANGELOG.md").decode().splitlines() if ln.startswith("- ")]
    assert lines[0].startswith("- 18 January 2027") and lines[1].startswith("- 18 December 2026")
    assert show(booted, b, f"archive/LCT_Dashboard_{DATE}.html") == show(booted, "main", f"archive/LCT_Dashboard_{DATE}.html")


def test_publish_needs_a_bootstrapped_remote(env):
    with pytest.raises(DP.PublishError, match="no main branch"):
        DP.publish(make_build(env["root"]), env["work"], env["remote"])
    assert remote_refs(env) == {}


def test_dry_run_pushes_nothing(booted):
    before = remote_refs(booted)
    r = DP.publish(make_build(booted["root"]), booted["work"], booted["remote"], dry_run=True)
    assert r["dry_run"] and r["branch"] == f"publish/{DATE}" and r["changelog_line"].startswith("- 18 December 2026 \u2013 Latest data: ")
    assert remote_refs(booted) == before


def test_push_guard_never_pushes_main_or_forces(tmp_path):
    for refspec in ("HEAD:refs/heads/main", "+HEAD:refs/heads/publish/2026-12-18", "HEAD:refs/heads/other", "HEAD:refs/tags/x"):
        with pytest.raises(DP.PublishError):
            DP._push(str(tmp_path), "unused", refspec)
    with pytest.raises(DP.PublishError):
        DP._push(str(tmp_path), "unused", "HEAD:refs/heads/publish/x", bootstrap=True)
    import inspect
    src = inspect.getsource(DP)
    assert src.count("bootstrap=True") == 1 and "--force" not in src and '"-f", "push"' not in src


def test_remote_urls_with_credentials_are_refused(tmp_path):
    assert DP.check_remote(DP.DEFAULT_REMOTE) == DP.DEFAULT_REMOTE
    for bad in ("https://token@github.com/UKPN-DSO/LCT-tracker-dashboard.git", "https://user:pw@github.com/a/b.git",
                "https://example.org/a/b.git", "ssh://git@github.com/a/b.git", str(tmp_path / "missing")):
        with pytest.raises(DP.PublishError):
            DP.check_remote(bad)


def test_pr_link_format():
    assert DP.pr_link(DP.DEFAULT_REMOTE, "publish/2026-12-18") == \
        "https://github.com/UKPN-DSO/LCT-tracker-dashboard/compare/main...publish/2026-12-18?expand=1"
    assert DP.pr_link("https://github.com/o/r", "publish/x") == "https://github.com/o/r/compare/main...publish/x?expand=1"


def test_working_copy_is_never_the_project_repository(tmp_path):
    with pytest.raises(DP.PublishError, match="cannot be the project repository"):
        DP.ensure_repo(REPO)
    assert DP.default_repo_dir().replace("\\", "/").endswith("/publish/LCT-tracker-dashboard")


def test_default_working_copy_is_git_ignored(monkeypatch):
    monkeypatch.delenv("LCT_MCS_WORKSPACE", raising=False)
    rel = os.path.relpath(os.path.join(DP.default_repo_dir(), "index.html"), REPO).replace("\\", "/")
    assert subprocess.run(["git", "-C", REPO, "check-ignore", "-q", rel]).returncode == 0


def test_cli_prints_the_pr_link(booted, capsys):
    assert DP.main(["--build", make_build(booted["root"]), "--repo-dir", booted["work"], "--remote", booted["remote"]]) == 0
    out = capsys.readouterr().out
    assert f"compare/main...publish/{DATE}?expand=1" in out
    res = json.loads(next(ln for ln in out.splitlines() if ln.startswith(DP.JOB_RESULT_PREFIX))[len(DP.JOB_RESULT_PREFIX):])
    assert res["ok"] and res["branch"] == f"publish/{DATE}"
    assert DP.main(["--build", make_build(booted["root"], name="dm_x", qa=False), "--repo-dir", booted["work"], "--remote", booted["remote"]]) == 2


# ------------------------------------------------------------------ /data-status publish step
class _FakeStore:
    def __init__(self, root):
        self.root = root
        self.repo_root = root

    def path(self, *p):
        return os.path.join(self.root, *p)


def _app(root, extra=None):
    from flask import Flask
    from data_manager import review_web
    app = Flask(__name__, template_folder=os.path.join(REPO, "templates"))
    if extra:
        app.config["LCT_PUBLISH_EXTRA_ARGS"] = extra
    review_web.init_app(app, store=_FakeStore(root))
    return app


def test_publish_route_requires_confirmation_and_a_passed_build(env):
    make_build(env["root"], name="dm_ok")
    make_build(env["root"], name="dm_bad", qa=False)
    c = _app(env["root"]).test_client()
    folder = os.path.join("review_build", "dm_ok")
    r = c.post("/api/review/publish", json={"folder": folder})
    assert r.status_code == 400 and "I have reviewed this build and want to open a publication pull request" in r.get_json()["error"]
    assert c.post("/api/review/publish", json={"folder": "review_build/none", "confirm_publish": True}).status_code == 404
    r = c.post("/api/review/publish", json={"folder": os.path.join("review_build", "dm_bad"), "confirm_publish": True})
    assert r.status_code == 409
    assert c.get("/api/review/publish/status").get_json()["state"] == "IDLE"


def test_publish_route_runs_the_cli_in_the_background_and_shows_the_pr_link(booted):
    make_build(booted["root"], name="dm_ok")
    app = _app(booted["root"], ["--repo-dir", booted["work"], "--remote", booted["remote"]])
    c = app.test_client()
    r = c.post("/api/review/publish?wait=1", json={"folder": os.path.join("review_build", "dm_ok"), "confirm_publish": True})
    assert r.status_code == 202
    j = c.get("/api/review/publish/status").get_json()
    assert j["state"] == "PULL_REQUEST_BRANCH_PUSHED", j
    assert j["pr_link"].endswith(f"compare/main...publish/{DATE}?expand=1") and f"refs/heads/publish/{DATE}" in remote_refs(booted)


def test_data_status_template_offers_publish_only_for_passed_builds():
    t = open(os.path.join(REPO, "templates", "review_builds.html"), encoding="utf-8").read()
    assert "{% if b.publishable %}" in t and "Publish to live site" in t
    assert "I have reviewed this build and want to open a publication pull request" in t and "/api/review/publish" in t
    from data_manager import review_web
    assert review_web.publishable({"data_qa": "10/10", "browser": "5/5", "file": "LCT_Dashboard_2026-12-18.html"})
    for b in ({"data_qa": "9/10", "browser": "5/5"}, {"data_qa": "10/10", "browser": "not run"}, {"data_qa": "0/0", "browser": "5/5"}):
        assert not review_web.publishable(dict(b, file="LCT_Dashboard_2026-12-18.html"))
    assert not review_web.publishable({"data_qa": "10/10", "browser": "5/5", "file": "dashboard_review.html"})


def test_nothing_touches_the_repository_root_dashboard():
    import inspect
    src = inspect.getsource(DP)
    assert "dashboard.html\"" not in src.replace("repository-root dashboard.html", "")
