"""Rendered System Update and cross-page state regressions for Part 4.

The Node fixture executes the shipped renderer with a small DOM stub. It does
not claim screenshot, layout, browser-engine, Docker or live-service coverage.
"""
import json
import shutil
import subprocess

import pytest

from romarr import ui


def _node(script: str, payload: dict) -> str:
    """Run first-party UI logic in Node without a network or application server."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node unavailable; rendered UI regression not executed")
    result = subprocess.run(
        [node, "-e", script, json.dumps(payload)],
        capture_output=True, text=True, timeout=25, check=False,
    )
    assert result.returncode == 0, result.stderr[:1600]
    return result.stdout.strip()


def _helpers() -> str:
    """Select exactly the installed shared presentation helpers."""
    start = ui.JS.index("/* Present only verified backend identity")
    stop = ui.JS.index("RENDER.stats=async()=>", start)
    return ui.JS[start:stop]


_BASE = r"""
const data=JSON.parse(process.argv[1]);
const esc=s=>String(s==null?'':s).replace(/[&<>"]/g,c=>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const root={innerHTML:''}, controls={};
const RENDER={};
const j=async()=>data;
let updateResponseStatus=200;
// Simulate the Update status response without using Node's network fetch.
const fetch=async url=>{
  if(url!=='/api/v1/update')throw Error('Unexpected fetch: '+url);
  const body=await j(url);
  const status=updateResponseStatus;
  return {ok:status>=200&&status<300,status,json:async()=>body};
};
const setTimeout=()=>{};
const $=selector=>{
  if(selector==='#page')return root;
  const markup=root.innerHTML+Object.values(controls).map(control=>control.innerHTML).join('');
  if(['#up-check','#up-apply','#up-plugins','#up-pr-restore'].includes(selector)
      &&!markup.includes('id="'+selector.slice(1)+'"'))return null;
  return controls[selector]||(controls[selector]={
    innerHTML:'',textContent:'',onclick:null,disabled:false
  });
};
const toast=()=>{},go=()=>{},confirm=()=>false;
"""


def _update(payload: dict, *, status: int = 200) -> dict:
    """Execute the real Update renderer, including its conditional controls."""
    start = ui.JS.index("RENDER.update=async()=>")
    stop = ui.JS.index("RENDER.logs=async()=>", start)
    date_helpers = ui.JS[ui.JS.index("const _parseUtc="):ui.JS.index("let PLATFORMS=")]
    script = (_BASE + date_helpers + _helpers() + ui.JS[start:stop]
              + f"\nupdateResponseStatus={json.dumps(status)};" + """
RENDER.update().then(()=>console.log(JSON.stringify({
  html:root.innerHTML+Object.values(controls).map(control=>control.innerHTML).join(''),
  check_bound:typeof controls['#up-check']?.onclick==='function'
}))).catch(e=>{console.error(String(e));process.exitCode=1;});
""")
    return json.loads(_node(script, payload))


def _stats_banner(stats: dict, update: dict | None) -> str:
    """Render the shared Stats update banner independently of charts/actions."""
    script = (_BASE + _helpers() + """
console.log(JSON.stringify(statsUpdateMessage(data.stats,data.update)));
""")
    return json.loads(_node(script, {"stats": stats, "update": update}))


def _payload(**overrides) -> dict:
    """Supply conservative, version-pinned API response fixtures."""
    result = {
        "running_version": "1.8.1",
        "latest_version": "1.8.2",
        "update_available": False,
        "check_status": {"state": "never_checked"},
        "install": {"kind": "docker", "can_apply": False},
        "settings": {
            "auto_update": True, "auto_update_effective": False,
            "update_check": True, "update_channel": "stable",
        },
        "plugins": {}, "docker_guidance": ["Review host deployment."],
        "update_log": "",
    }
    result.update(overrides)
    return result


@pytest.mark.parametrize("state,label", [
    ("current", "Up to date"), ("never_checked", "Update check pending"),
    ("unknown", "Update status unverified"), ("error", "Update check failed"),
])
def test_update_page_renders_each_nonavailable_verdict(state, label):
    """A false Boolean alone must never mean a successful current check."""
    html = _update(_payload(check_status={"state": state}))["html"]
    assert 'id="update-heading">' + label + "</h2>" in html
    assert "<span>Last known release</span>" in html or state == "current"


def test_update_page_available_uses_positive_check_not_legacy_boolean():
    """A validated available state drives the tile, not a cached Boolean."""
    html = _update(_payload(check_status={"state": "available"},
                            update_available=False))["html"]
    assert 'id="update-heading">Update available</h2>' in html
    assert "<span>Latest on GitHub</span>" in html


@pytest.mark.parametrize("status", [401, 503])
def test_update_page_rejects_http_error_even_with_available_status_body(status):
    result = _update(_payload(
        check_status={"state": "available"},
        install={"kind": "git", "can_apply": True},
    ), status=status)
    assert "Could not read update status." in result["html"]
    assert 'id="up-apply"' not in result["html"]
    assert not result["check_bound"]


def test_update_page_docker_configured_is_not_effective():
    """A saved preference never authorizes an in-container Docker update."""
    result = _update(_payload(check_status={"state": "available"}))
    html = result["html"]
    assert "Update the container image from your Docker host." in html
    assert 'id="up-check"' in html and result["check_bound"]
    assert 'id="up-apply"' not in html


def test_update_page_git_eligible_keeps_manual_action():
    """Keep the original Update now action for capable Git installations."""
    html = _update(_payload(
        check_status={"state": "available"},
        install={"kind": "git", "can_apply": True},
        settings={"auto_update": True, "auto_update_effective": True},
    ))["html"]
    assert "ROMarr can install Stable updates automatically." in html
    assert 'id="up-apply"' in html


def test_update_page_legacy_absence_is_honest():
    """Older APIs with no check/capability/build fields must not claim current."""
    result = _update({"running_version": "0.0.0+unknown",
                      "install": {"kind": "none"}})
    html = result["html"]
    assert 'id="update-heading">Update status unverified</h2>' in html
    assert "<span>Build type</span><strong>Unknown</strong>" in html
    assert result["check_bound"]


def test_update_page_escapes_identity_and_preserves_optional_sections():
    """Neither untrusted source identity nor plugin/log data may become markup."""
    html = _update(_payload(
        build={"type": "development", "source_ref": "refs/heads/<img src=x>",
               "source_revision": "f" * 40, "source_repository": "foo/bar"},
        plugins={"<img>": {"source": "<script>", "ref": "main"}},
        update_log="<script>alert(1)</script>",
    ))["html"]
    assert "&lt;img src=x&gt;" in html and "<img src=x>" not in html
    assert "&lt;script&gt;" in html and "<script>" not in html
    assert "ROM Hub plugins" in html and "Last self-update log" in html
    assert 'id="up-plugins"' in html


def test_stats_banner_requires_real_availability_and_effective_capability():
    """Rendered Stats wording must respect Docker's inability to self-apply."""
    stats = {"version": "1.8.1"}
    status = _payload(check_status={"state": "available"},
                      update_available=True)
    banner = _stats_banner(stats, status)
    assert "Update available" in banner and "Docker cannot apply" in banner
    assert "applies on the next daily check" not in banner
    assert _stats_banner(stats, _payload(check_status={"state": "current"})) == ""


def test_stats_banner_explains_disabled_scheduled_checks():
    """An available release does not turn a disabled scheduler back on."""
    stats = {"version": "1.8.1"}
    state = _payload(check_status={"state": "available"},
                     install={"kind": "git", "can_apply": True},
                     settings={"auto_update": True,
                               "auto_update_effective": False,
                               "update_check": False})
    banner = _stats_banner(stats, state)
    assert "Scheduled update checks are disabled" in banner
    assert "applies on the next daily check" not in banner


def test_stats_banner_handles_failed_and_mismatched_status():
    """Do not reuse a stale or mismatched Update API verdict as current."""
    stats = {"version": "1.8.1"}
    assert "Update status: error" in _stats_banner(
        stats, _payload(check_status={"state": "error"}))
    assert "Update status unavailable" in _stats_banner(
        stats, _payload(running_version="1.8.2"))
    assert "Update status unavailable" in _stats_banner(stats, None)


def test_update_ignores_late_api_response_after_navigation():
    """A previous page's fetch must not repaint an unrelated newer page."""
    start = ui.JS.index("RENDER.update=async()=>")
    stop = ui.JS.index("RENDER.logs=async()=>", start)
    setup = _BASE.replace(
        "const j=async()=>data;",
        "let activePage='update',pageVersion=1,resume;"
        "const j=()=>new Promise(resolve=>{resume=resolve;});",
    )
    script = setup + _helpers() + ui.JS[start:stop] + """
const pending=RENDER.update();
root.innerHTML='<div>New page</div>';
activePage='status';pageVersion=2;
resume(data);
pending.then(()=>console.log(JSON.stringify(root.innerHTML)))
  .catch(e=>{console.error(String(e));process.exitCode=1;});
"""
    assert json.loads(_node(script, _payload())) == "<div>New page</div>"


def test_stats_ignores_late_update_response_after_navigation():
    """An extra Stats update-status fetch must respect page generation."""
    start = ui.JS.index("RENDER.stats=async()=>")
    stop = ui.JS.index("RENDER.queue=async()=>", start)
    setup = _BASE.replace(
        "const j=async()=>data;",
        "let activePage='stats',pageVersion=1,resume;"
        "const j=url=>url==='/api/v1/stats'?Promise.resolve(data.stats)"
        ":url==='/api/v1/update'?new Promise(resolve=>{resume=resolve;})"
        ":Promise.reject(new Error('optional audit unavailable'));",
    )
    script = setup + _helpers() + ui.JS[start:stop] + """
const pending=RENDER.stats();
root.innerHTML='<div>New page</div>';
activePage='status';pageVersion=2;
resume(data.update);
pending.then(()=>console.log(JSON.stringify(root.innerHTML)))
  .catch(e=>{console.error(String(e));process.exitCode=1;});
"""
    assert json.loads(_node(script, {
        "stats": {"version": "1.8.1"},
        "update": _payload(),
    })) == "<div>New page</div>"


def test_status_ignores_late_health_response_after_navigation():
    """Health data arriving late must not repaint another page."""
    start = ui.JS.index("RENDER.status=async()=>")
    stop = ui.JS.index("\n};\n", start) + 4
    setup = _BASE.replace(
        "const j=async()=>data;",
        "let activePage='status',pageVersion=1,resume;"
        "const j=()=>new Promise(resolve=>{resume=resolve;});",
    )
    script = setup + _helpers() + ui.JS[start:stop] + """
const pending=RENDER.status();
root.innerHTML='<div>New page</div>';
activePage='update';pageVersion=2;
resume(data);
pending.then(()=>console.log(JSON.stringify(root.innerHTML)))
  .catch(e=>{console.error(String(e));process.exitCode=1;});
"""
    assert json.loads(_node(script, {"version": "1.8.1"})) == "<div>New page</div>"


def test_stats_and_status_use_same_verified_build_presentation():
    """Cross-page UI should share one escaped build-identity presenter."""
    source = ui.JS
    assert "buildIdentityLine(h.build)" in source
    assert "const known=hasUpdateBuildIdentity(build)" in source
    assert "if(!hasUpdateBuildIdentity(build))" in source
    assert "up.running_version===s.version?up.build:null" in source
    for marker in ("RENDER.stats=async()=>", "RENDER.status=async()=>",
                   "RENDER.update=async()=>", "RENDER.queue=async()=>"):
        assert marker in source

@pytest.mark.parametrize("phase", ["health", "formats"])
def test_status_overlapping_refreshes_keep_newest_result(phase):
    """Overlapping Status renders must not let an earlier response win."""
    start = ui.JS.index("RENDER.status=async()=>")
    stop = ui.JS.index("\n};\n", start) + 4
    setup = r"""
const data=JSON.parse(process.argv[1]);
const root={innerHTML:''},controls={},RENDER={};
let activePage='status',pageVersion=1;
const $=selector=>selector==='#page'?root:(controls[selector]??={
  innerHTML:'',textContent:'',style:{},value:'',querySelectorAll:()=>[]
});
const esc=s=>String(s??'');
const buildIdentityLine=()=>'',ggrequestzCard=()=>'';
const playCard=()=>'',moonlightCard=()=>'';
const wireGGRequestz=()=>{},wireMoonlight=()=>{};
const health=[],formats=[];
const j=url=>new Promise(resolve=>{
  if(url==='/api/v1/system/status')health.push(resolve);
  else if(url==='/api/v1/frontend/formats')formats.push(resolve);
  else throw Error('unexpected request '+url);
});
"""
    exercise = r"""
(async()=>{
  const oldRender=RENDER.status();
  let latestRender;
  if(data.phase==='health'){
    latestRender=RENDER.status();
    health[1]({version:'CURRENT-VERSION'});await Promise.resolve();
    health[0]({version:'STALE-VERSION'});await Promise.resolve();
    const ok=root.innerHTML.includes('CURRENT-VERSION')
      &&!root.innerHTML.includes('STALE-VERSION');
    for(const finish of formats)finish({formats:[]});
    await Promise.all([oldRender,latestRender]);
    return ok;
  }
  health[0]({version:'STALE-VERSION'});await Promise.resolve();
  latestRender=RENDER.status();
  health[1]({version:'CURRENT-VERSION'});await Promise.resolve();
  formats[1]({formats:[{name:'current',label:'CURRENT-FORMAT'}]});
  await Promise.resolve();
  formats[0]({formats:[{name:'stale',label:'STALE-FORMAT'}]});
  await Promise.resolve();
  await Promise.all([oldRender,latestRender]);
  return controls['#fe-row'].innerHTML.includes('CURRENT-FORMAT')
    &&!controls['#fe-row'].innerHTML.includes('STALE-FORMAT');
})().then(ok=>console.log(JSON.stringify({ok})))
  .catch(e=>{console.error(String(e));process.exitCode=1;});
"""
    script = setup + ui.JS[start:stop] + exercise
    assert json.loads(_node(script, {"phase": phase}))["ok"]


def test_nightly_update_page_shows_verified_revisions_without_stable_tag_fallback():
    """An official Nightly displays commit revisions instead of the stable tag."""
    running, latest = "a" * 40, "b" * 40
    html = _update(_payload(
        running_version="0.0.0+unknown", latest_version="1.8.1",
        check_status={"state": "available", "channel": "nightly",
                      "running_revision": running, "latest_revision": latest},
        settings={"update_channel": "nightly", "auto_update": True,
                  "auto_update_effective": False},
    ))["html"]
    assert "Nightly · aaaaaaaa" in html
    assert "Latest Nightly revision" in html
    assert "<strong>bbbbbbbb</strong>" in html
    assert "A newer official Nightly revision was verified" in html
    assert "<strong>1.8.1</strong>" not in html
    assert 'id="up-apply"' not in html


def test_nightly_missing_metadata_does_not_make_release_current():
    """A failed or untrusted Nightly check remains visibly inconclusive."""
    html = _update(_payload(
        running_version="0.0.0+unknown", latest_version="1.8.1",
        check_status={"state": "unknown", "channel": "nightly",
                      "reason": "nightly_build_unverified"},
        settings={"update_channel": "nightly", "auto_update": False},
    ))["html"]
    assert "Could not verify Nightly availability" in html
    assert 'id="update-heading">Update status unverified</h2>' in html
    assert "<strong>1.8.1</strong>" not in html


@pytest.mark.parametrize("build_type", ["release", "development"])
def test_update_page_matching_nightly_revision_keeps_installed_identity(build_type):
    """Equal verified revisions show current and retain release build identity."""
    revision = "a" * 40
    path = "refs/tags/v1.8.1" if build_type == "release" else "refs/heads/main"
    html = _update(_payload(
        build={"type": build_type, "source_ref": path, "source_revision": revision,
               "source_repository": "BlizzHacker/romarr"},
        check_status={"state": "current", "channel": "nightly",
                      "running_revision": revision, "latest_revision": revision},
        settings={"update_channel": "nightly"},
        install={"kind": "git", "can_apply": True},
    ))["html"]
    assert 'id="update-heading">Up to date</h2>' in html
    assert 'id="up-apply"' not in html
    assert "<span>Latest Nightly revision</span><strong>aaaaaaaa</strong>" in html
    installed = "1.8.1" if build_type == "release" else "Nightly · aaaaaaaa"
    assert f"<span>Installed version</span><strong>{installed}</strong>" in html


def test_stats_nightly_banner_reports_revisions_not_release_versions():
    """Stats must not describe a Nightly check as a stable release update."""
    running, latest = "a" * 40, "b" * 40
    update = _payload(
        running_version="0.0.0+unknown", latest_version="1.8.1",
        check_status={"state": "available", "channel": "nightly",
                      "running_revision": running, "latest_revision": latest})
    banner = _stats_banner({"version": "0.0.0+unknown"}, update)
    assert "Nightly revision" in banner and "bbbbbbbb" in banner
    assert "aaaaaaaa" in banner
    assert "1.8.1 is available" not in banner


def test_update_check_failure_hides_stale_apply_until_fresh_check():
    """A lost check request cannot leave yesterday's install action enabled."""
    start = ui.JS.index("RENDER.update=async()=>")
    stop = ui.JS.index("RENDER.logs=async()=>", start)
    setup = _BASE.replace("const j=async()=>data;", """
let failed=true;
const document={activeElement:null,body:{}};
const j=async(path)=>{
  if(path==='/api/v1/command'){
    if(failed)throw Error('Network unavailable');
    return {ok:true,state:'available'};
  }
  return data;
};
""")
    exercise = """
(async()=>{
  await RENDER.update();
  const check=$('#up-check');
  const before=Boolean($('#up-apply'));
  await check.onclick({currentTarget:check});
  const afterFailure=Boolean($('#up-apply'));
  const message=$('#up-msg').innerHTML;
  failed=false;
  await $('#up-check').onclick({currentTarget:$('#up-check')});
  console.log(JSON.stringify([before,afterFailure,message,Boolean($('#up-apply'))]));
})().catch(e=>{console.error(String(e));process.exitCode=1;});
"""
    source = setup + _helpers() + ui.JS[start:stop] + exercise
    before, after_failure, message, after_success = json.loads(_node(source, _payload(
        install={"kind": "git", "can_apply": True},
        check_status={"state": "available"},
    )))
    assert before and after_success
    assert not after_failure
    assert "Network unavailable" in message


def test_windows_update_method_uses_the_local_launcher_marker(monkeypatch):
    """Only a local packaged Windows backend identifies itself as Windows."""
    monkeypatch.setenv("ROMARR_DESKTOP", "1")
    assert 'id="page" data-romarr-update-method="windows"' in ui.page()
    monkeypatch.delenv("ROMARR_DESKTOP")
    assert 'data-romarr-update-method="windows"' not in ui.page()


@pytest.mark.parametrize("check", [
    {"state": "available", "channel": "nightly", "running_revision": "a" * 40},
    {"state": "available", "channel": "nightly", "running_revision": "a" * 40,
     "latest_revision": "a" * 40},
    {"state": "available", "channel": "stable"},
])
def test_update_page_cannot_offer_install_for_invalid_or_stale_nightly_verdict(check):
    """Require a consistent comparison for the current channel before offering an update."""
    html = _update(_payload(
        check_status=check, settings={"update_channel": "nightly"},
        install={"kind": "git", "can_apply": True},
    ))["html"]
    assert 'id="update-heading">Update status unverified</h2>' in html
    assert 'id="up-apply"' not in html
