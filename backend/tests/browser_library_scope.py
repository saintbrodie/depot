"""Run explicitly with pytest after building frontend/dist and installing Playwright Chromium."""

import socket
import time
from threading import Thread

import pytest
import uvicorn
from playwright.sync_api import expect, sync_playwright
from creative_fixtures import blank_font
from test_creative_groups import _group_fixture, _png, _write
from test_product_matching import motion_pack, scan_items


def test_local_ai_query_consent_is_separate_from_processing(local_browser, tmp_path):
    context, page, url = local_browser
    root = tmp_path / "Local AI consent"
    root.mkdir()
    created = context.request.post("/api/libraries", data={"name": root.name, "root_path": str(root)})
    assert created.ok
    library_id = created.json()["id"]
    page.goto(url + "/admin?tab=ai")
    row = page.get_by_role("row").filter(has_text=root.name)
    mode = row.get_by_role("combobox", name=f"Processing mode for {root.name}")
    query = row.get_by_role("checkbox", name="Send search terms to model")
    expect(mode).to_have_value("off")
    expect(query).to_be_disabled()
    mode.select_option("manual")
    expect(query).to_be_enabled()
    expect(query).not_to_be_checked()
    query.click()
    expect(query).to_be_checked()
    assert context.request.get(f"/api/ai/libraries/{library_id}/policy").json()["allow_query_embedding"]
    mode.select_option("off")
    expect(query).to_be_disabled()
    expect(query).not_to_be_checked()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_offline_source_review_batch_and_search_preview(local_browser, app_client, tmp_path):
    context, page, url = local_browser
    _, factory, _ = app_client
    root = tmp_path / "Offline sources"
    motion_pack(root, "Source Test", shortcut=0)
    created = context.request.post("/api/libraries", data={"name": root.name, "root_path": str(root)})
    assert created.ok
    item_id = scan_items(factory, created.json()["id"])["Source Test"]
    page.goto(url + f"/assets/{item_id}")
    page.get_by_role("link", name="Review sources").click()
    expect(page.get_by_role("heading", name="Enrichment Center")).to_be_visible()
    expect(page.get_by_text("fab · suggested", exact=True)).to_be_visible()
    page.get_by_role("button", name="Queue confirmation").click()
    expect(page.get_by_role("heading", name="1 queued review")).to_be_visible()
    page.get_by_role("button", name="Apply queued reviews").click()
    expect(page.get_by_text("fab · confirmed", exact=True)).to_be_visible()
    page.get_by_role("button", name="Undo batch review").click()
    expect(page.get_by_text("fab · suggested", exact=True)).to_be_visible()
    page.get_by_role("button", name="Add web source").click()
    dialog = page.get_by_role("dialog", name="Find Online")
    dialog.get_by_label("Search terms").fill("Generated Motion")
    dialog.get_by_label("Website").select_option("fab")
    dialog.get_by_role("button", name="Review search the web").click()
    expect(dialog.get_by_text("Generated Motion site:fab.com", exact=True)).to_be_visible()
    reviewed_url = dialog.get_by_role("link", name="Open Brave").get_attribute("href")
    assert reviewed_url.startswith("/api/enrichment/browser-search?")
    assert context.request.get(reviewed_url, max_redirects=0).status == 307
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_supported_formats_matches_registry_on_desktop_and_phone(local_browser):
    context, page, url = local_browser
    registry = context.request.get("/api/capabilities/formats").json()["formats"]
    gif = next(row for row in registry if row["id"] == "gif")
    page.goto(url + "/help/formats")
    expect(page.get_by_role("heading", name="Supported formats")).to_be_visible()
    page.get_by_label("Find a format").fill(".gif")
    section = page.get_by_role("region", name="GIF", exact=True)
    expect(section).to_be_visible()
    for operation, label in (("cataloging", "Cataloging"), ("preview", "Preview"), ("component_export", "Component export")):
        expect(section.locator("dl > div").filter(has=page.get_by_text(label, exact=True)).locator("dd")).to_have_text(
            gif["operations"][operation]
        )
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_review_variant_group_and_undo(local_browser, tmp_path):
    context, page, url = local_browser
    root = tmp_path / "Graphics library"
    _group_fixture(root)
    created = context.request.post("/api/libraries", data={"name": root.name, "root_path": str(root)})
    assert created.ok
    library_id = created.json()["id"]
    assert context.request.post(f"/api/libraries/{library_id}/scan").ok
    deadline = time.monotonic() + 30
    variant_id = None
    while time.monotonic() < deadline:
        response = context.request.get("/api/assets", params={"library_id": library_id, "q": "Beacon", "result_mode": "packs"})
        assert response.ok
        variant_id = next((row["id"] for row in response.json()["items"] if row.get("virtual_item")), None)
        if variant_id:
            break
        time.sleep(0.15)
    assert variant_id
    page.goto(url + f"/items/{variant_id}")
    expect(page.get_by_text("Why grouped?", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="Contents (5)")).to_be_visible()
    expect(page.get_by_text("512 × 512", exact=False).last).to_be_visible()
    page.get_by_role("button", name="Show separately", exact=True).click()
    expect(page.get_by_role("heading", name="Contents (0)")).to_be_visible()
    page.reload()
    page.get_by_role("button", name="Undo", exact=True).click()
    expect(page.get_by_role("heading", name="Contents (5)")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_product_variant_font_and_track_list_on_desktop_and_phone(local_browser, tmp_path):
    context, page, url = local_browser
    page.emulate_media(reduced_motion="reduce")
    root = tmp_path / "Creative products"
    _group_fixture(root)
    _write(root, "Fixture.ttf", blank_font())
    _write(root, "Sound/Disc 01/01.wav", b"RIFF\0\0\0\0WAVE")
    for role in ("Albedo", "Normal", "Roughness"):
        _png(root, f"Textures/Oak_{role}.png", 20)
    track_list = tmp_path / "track-list.csv"
    track_list.write_text("disc,track,title\n1,1,Generated Chime", encoding="utf-8")
    created = context.request.post("/api/libraries", data={"name": root.name, "root_path": str(root)})
    assert created.ok
    library_id = created.json()["id"]
    assert context.request.post(f"/api/libraries/{library_id}/scan").ok
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        items = context.request.get("/api/assets", params={"library_id": library_id}).json()["items"]
        by_name = {item["original_name"]: item for item in items}
        variant = next((item for item in items if item.get("virtual_item") and item["title"] == "Beacon"), None)
        material = next((item for item in items if item.get("virtual_item") and item["title"] == "Oak"), None)
        if variant and material and {"Fixture.ttf", "01.wav"} <= by_name.keys():
            break
        time.sleep(0.15)
    else:
        pytest.fail("Product inventory did not finish")
    page.goto(url + f"/items/{variant['id']}")
    selector = page.get_by_label("Format and size")
    expect(selector).to_be_visible()
    selector.focus()
    selector.press("End")
    expect(page.get_by_role("link", name="Download selected file")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.goto(url + f"/assets/{by_name['Fixture.ttf']['id']}")
    page.get_by_label("Sample text").fill("Fixture letters")
    page.get_by_role("button", name="Render sample").click()
    expect(page.get_by_role("img", name="Fixture letters")).to_be_visible()
    page.goto(url + f"/items/{material['id']}")
    page.get_by_role("button", name="Preview material on a sphere").click()
    expect(page.get_by_role("img", name="Material on a lit sphere")).to_be_visible()
    expect(page.get_by_role("slider", name="Rotate material")).to_be_visible()
    page.goto(url + f"/assets/{by_name['01.wav']['id']}")
    opener = page.get_by_role("button", name="Import track titles")
    opener.click()
    expect(page.get_by_role("button", name="Close dialog")).to_be_focused()
    page.keyboard.press("Escape")
    expect(opener).to_be_focused()
    opener.click()
    dialog = page.get_by_role("dialog", name="Import track titles")
    dialog.get_by_label("Track list (.txt or .csv)").set_input_files(track_list)
    dialog.get_by_role("button", name="Review matches").click()
    expect(dialog.get_by_text("Generated Chime", exact=False)).to_be_visible()
    dialog.get_by_role("button", name="Apply 1 title").click()
    expect(page.get_by_role("heading", name="Generated Chime", exact=True).first).to_be_visible()
    page.get_by_role("button", name="Undo track titles").click()
    expect(page.get_by_role("heading", name="01", exact=True).first).to_be_visible()


def test_prepare_selected_files_and_resume_after_reload(local_browser, tmp_path):
    context, page, url = local_browser
    root = tmp_path / "Delivery fixtures"
    _group_fixture(root)
    request = context.request.post("/api/libraries", data={"name": root.name, "root_path": str(root)})
    assert request.ok
    library_id = request.json()["id"]
    assert context.request.post(f"/api/libraries/{library_id}/scan").ok
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        items = context.request.get("/api/assets", params={"library_id": library_id, "q": "Beacon"}).json()["items"]
        variant = next((row for row in items if row.get("virtual_item")), None)
        if variant:
            break
        time.sleep(0.15)
    else:
        pytest.fail("Variant inventory did not finish")
    page.goto(url + f"/items/{variant['id']}")
    page.get_by_role("button", name="Prepare package", exact=True).click()
    page.get_by_role("group", name="Files in package").get_by_role("checkbox").first.check()
    page.get_by_role("button", name="Review package").click()
    page.get_by_role("button", name="Queue package").click()
    link = page.get_by_role("link", name="Download prepared package")
    expect(link).to_be_visible(timeout=15000)
    href = link.get_attribute("href")
    first = context.request.get(href, headers={"Range": "bytes=0-3"})
    assert first.status == 206 and first.body() == b"PK\x03\x04"
    page.reload()
    expect(link).to_have_attribute("href", href)
    next_part = context.request.get(href, headers={"Range": "bytes=4-7", "If-Range": first.headers["etag"]})
    assert next_part.status == 206 and next_part.headers["etag"] == first.headers["etag"]
    page.get_by_role("button", name="Cancel package").click()
    expect(link).to_have_count(0)


def test_queue_scope_limited_scan(local_browser, tmp_path):
    context, page, url = local_browser
    root = tmp_path / "Design footage"
    for branch in ("Daily", "Reserved"):
        (root / branch).mkdir(parents=True)
        (root / branch / "sample.txt").write_bytes(b"generated")
    created = context.request.post("/api/libraries", data={
        "name": root.name, "root_path": str(root), "discovery_config": {"exclude_paths": ["Reserved"]},
    })
    assert created.ok
    endpoint = url + "/api/libraries/" + created.json()["id"] + "/scan"
    page.goto(url + "/libraries")
    page.locator("div.panel").filter(has=page.get_by_role("heading", name=root.name)).get_by_role(
        "button", name="More").click()
    page.get_by_role("menuitem", name="Scan a folder").click()
    dialog = page.get_by_role("dialog", name="Scan a folder")
    field = dialog.get_by_label("Folder relative to " + root.name)
    field.fill("Reserved")
    with page.expect_response(endpoint) as rejected:
        dialog.get_by_role("button", name="Scan folder").click()
    assert rejected.value.status == 422
    field.fill("Daily")
    with page.expect_response(endpoint) as queued:
        dialog.get_by_role("button", name="Scan folder").click()
    assert queued.value.ok and queued.value.request.post_data_json["subtree"] == "Daily"
    expect(dialog).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_browse_and_manage_library_set(local_browser, tmp_path):
    context, page, url = local_browser
    sample = tmp_path / "Sound effects"
    sample.mkdir()
    source = sample / "speaker.txt"
    source.write_bytes(b"generated speaker")
    existing = tmp_path / "Existing"
    existing.mkdir()
    linked = context.request.post("/api/libraries", data={"name": existing.name, "root_path": str(existing)})
    assert linked.ok
    page.goto(url + "/libraries")
    page.get_by_role("button", name="Create library set").click()
    dialog = page.get_by_role("dialog", name="Create library set")
    dialog.get_by_label("Set name").fill("Sound studio")
    dialog.get_by_label("Existing connection").select_option(linked.json()["id"])
    dialog.get_by_label("New location").fill(str(sample))
    dialog.get_by_role("button", name="Add location").click()
    dialog.get_by_role("button", name="Review locations").click()
    expect(dialog.get_by_text("Existing · Reuse connection")).to_be_visible()
    with page.expect_response(lambda r: r.url.endswith("/api/library-sets") and r.request.method == "POST") as response:
        dialog.get_by_role("button", name="Save library set").click()
    saved = response.value.json()
    assert not saved["members"][0]["scan_job_id"] and saved["members"][1]["scan_job_id"]
    summary = page.get_by_text("Sound studio · 2 locations", exact=True)
    summary.click()
    with page.expect_response(lambda r: "/api/assets?" in r.url and "library_set_id=" + saved["id"] in r.url):
        page.get_by_role("link", name="Browse Sound studio").click()
    if page.viewport_size["width"] < 980:
        page.get_by_role("button", name="Filters", exact=False).first.click()
    expect(page.get_by_label("Library set", exact=True)).to_have_value(saved["id"])
    page.goto(url + "/libraries")
    summary.click()
    page.get_by_role("button", name="Remove from set").first.click()
    expect(page.get_by_text("Sound studio · 1 location", exact=True)).to_be_visible()
    assert context.request.get("/api/libraries/" + linked.json()["id"]).ok
    assert source.read_bytes() == b"generated speaker"
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@pytest.fixture(params=[(1280, 800), (390, 844)], ids=["desktop", "phone"])
def local_browser(app_client, request):
    client, _, _ = app_client
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(client.app, lifespan="off", log_level="error"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            with sync_playwright() as playwright, playwright.chromium.launch() as browser:
                context = browser.new_context(base_url=url, viewport={"width": request.param[0], "height": request.param[1]})
                page = context.new_page()
                errors, outbound = [], []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                def local_only(route):
                    if route.request.url.startswith(url + "/"):
                        route.continue_()
                    else:
                        outbound.append(route.request.url)
                        route.abort()
                context.route("**/*", local_only)
                assert context.request.post("/api/auth/login", data={
                    "username": "admin", "password": "test-admin-pass-123",
                }).ok
                yield context, page, url
                assert not errors and not outbound
        finally:
            server.should_exit = True
            thread.join(timeout=10)


def test_review_and_save_library(local_browser, tmp_path):
    context, page, url = local_browser
    root = tmp_path / "Creative"
    child = root / "Unreal"
    child.mkdir(parents=True)
    (root / "peer.txt").write_text("synthetic", encoding="utf-8")
    sibling = tmp_path / "Separate"
    sibling.mkdir()
    def add(path):
        return context.request.post("/api/libraries", data={"name": path.name, "root_path": str(path)})
    assert add(child).ok
    page.goto(url + "/libraries")
    def button(name):
        return page.get_by_role("button", name=name, exact=True)
    button("Add Library").click()
    field = page.locator("#add-lib-root")
    field.fill(str(child))
    expect(page.get_by_text("View or edit the existing connection Unreal.")).to_be_visible()
    expect(button("Review")).to_be_disabled()
    field.fill(str(sibling))
    button("Review").click()
    expect(page.get_by_text("Excluded paths: None")).to_be_visible()
    button("Save only").click()
    expect(field).not_to_be_visible()
    button("Add Library").click()
    field.fill(str(root))
    expect(page.get_by_text("Already managed by Unreal", exact=False)).to_be_visible()
    button("Review").click()
    # Change topology in another session while the review is displayed.
    later = root / "Later"
    later.mkdir()
    assert add(later).ok
    button("Save and scan").click()
    expect(page.get_by_text("Already managed by Later", exact=False)).to_be_visible()
    button("Review").click()
    with page.expect_response(lambda r: r.url == url + "/api/libraries" and r.request.method == "POST") as response:
        button("Save and scan").click()
    saved = response.value.json()
    assert saved["scan_job_id"]
    assert set(saved["discovery_config"]["exclude_paths"]) == {"Unreal", "Later"}
    expect(field).not_to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

def test_original_playback_is_explicit(local_browser, app_client, tmp_path):
    import wave
    from sqlalchemy import select
    from app.models import Asset
    from app.models.catalog import CatalogOccurrence
    from app.services.indexer import scan_library

    context, page, url = local_browser
    _, factory, _ = app_client
    root = tmp_path / "Audio"
    root.mkdir()
    with wave.open(str(root / "Sample.wav"), "wb") as wav:
        wav.setparams((1, 1, 8000, 0, "NONE", ""))
        wav.writeframes(bytes([128]) * 8000)
    lib = context.request.post("/api/libraries", data={"name": "Audio", "root_path": str(root)}).json()
    with factory() as db:
        scan_library(db, lib["id"])
        asset_id = db.scalar(select(Asset.id).where(Asset.library_id == lib["id"]))
    originals = []
    page.on("request", lambda req: originals.append(req.url) if "/api/media/stream/" in req.url else None)
    page.goto(f"{url}/assets/{asset_id}")
    play = page.get_by_role("button", name="Play original file")
    expect(play).to_be_visible()
    assert not originals
    play.click()
    expect(page.locator("audio")).to_have_attribute("src", f"/api/media/stream/{asset_id}")
    with factory() as db:
        db.get(CatalogOccurrence, asset_id).allowed_operations_json = '["search","preview"]'
        db.commit()
    origins_before_reload = len(originals)
    page.reload()
    expect(page.get_by_text("Playback preview unavailable.")).to_be_visible()
    expect(play).to_have_count(0)
    expect(page.locator("audio")).to_have_count(0)
    assert len(originals) == origins_before_reload


def test_selected_folders_across_pages_and_reviewed_restore(local_browser, tmp_path):
    context, page, url = local_browser
    root = tmp_path / "Paged"
    for i in range(105):
        folder = root / f"Folder{i:03}"
        folder.mkdir(parents=True)
        (folder / "sample.txt").write_bytes(b"synthetic")
    another = tmp_path / "SecondLocation"
    another.mkdir()
    page.goto(url + "/libraries")
    def button(name):
        return page.get_by_role("button", name=name, exact=True)
    button("Add Library").click()
    location = page.locator("#add-lib-root")
    location.fill(str(root))
    page.get_by_role("combobox", name="Include", exact=True).select_option("selected")
    button("Browse folders").click()
    checks = page.get_by_role("checkbox", name="Folder", exact=False)
    expect(checks).to_have_count(100)
    button("Select visible").click()
    expect(page.locator('input[type="checkbox"]:checked').and_(checks)).to_have_count(100)
    button("Clear visible").click()
    expect(page.locator('input[type="checkbox"]:checked').and_(checks)).to_have_count(0)
    checks.first.focus()
    checks.first.press("Space")
    button("Load more folders").click()
    expect(checks).to_have_count(105)
    checks.last.check()
    first = checks.first.locator("..").inner_text().strip()
    last = checks.last.locator("..").inner_text().strip()
    location.fill(str(another))
    location.fill(str(root))
    button("Browse folders").click()
    button("Load more folders").click()
    expect(page.get_by_role("checkbox", name=first, exact=True)).to_be_checked()
    expect(page.get_by_role("checkbox", name=last, exact=True)).to_be_checked()
    button("Review").click()
    with page.expect_response(lambda r: r.url == url + "/api/libraries" and r.request.method == "POST") as saved:
        button("Save only").click()
    library = saved.value.json()
    assert set(library["discovery_config"]["include_paths"]) == {first, last}
    def open_policy():
        button("More actions for Paged").click()
        page.get_by_role("menuitem", name="Automatic Discovery Policy").click()
    open_policy()
    page.get_by_role("combobox", name="Include", exact=True).select_option("all")
    button("Preview inventory").click()
    expect(button("Apply policy")).to_be_enabled(timeout=30000)
    button("Apply policy").click()
    expect(button("Apply policy")).to_have_count(0)
    open_policy()
    page.get_by_label("Previous policies").select_option(index=1)
    expect(page.get_by_role("combobox", name="Include", exact=True)).to_have_value("selected")
    button("Preview inventory").click()
    expect(button("Apply policy")).to_be_enabled(timeout=30000)
    button("Apply policy").click()
    expect(button("Apply policy")).to_have_count(0)
    saved_config = context.request.get("/api/libraries/" + library["id"]).json()["discovery_config"]
    assert set(saved_config["include_paths"]) == {first, last}
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
