"""Review one Studio agent run with a disposable browser and a read-only in-process API."""
import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit, unquote

from playwright.async_api import async_playwright, expect

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from studio_asgi import invoke

ORIGIN = "http://studio.invalid"


async def asgi(app, request):
    """Feed an intercepted browser request to the actual FastAPI application in this process."""
    parsed = urlsplit(request.url)
    if request.method != "GET" and not (request.method == "POST" and
            parsed.path in {"/api/scene-inspection", "/api/scene-roofs"}):
        raise ValueError("Review mode does not allow this operation")
    status, payload = await invoke(app, request.method, request.url, request.post_data_buffer or b"", request.headers)
    if status != 200:
        raise ValueError((parsed.path, status, payload[:300]))
    return payload


@asynccontextmanager
async def review_browser(site, workspace, channel, *, show=False):
    """The review CLI owns this process. Never connect it to an existing browser or backend."""
    site = site.resolve()
    if not (site / "index.html").is_file():
        raise ValueError("Supply a built Studio site directory")
    from backend.archive_fs import Directory, agent_root
    from backend.csi_store import CsiRunStore
    history = Directory.open(agent_root(workspace)).child("runs")
    history.check()
    os.environ["SRTS_RUNS_DIR"] = str(history.path)
    from backend import main
    if main._csi_store.root != history.path:
        raise RuntimeError("The process has a different history root. Use a fresh review process.")
    main._csi_store = CsiRunStore(history)
    app = main.app

    async def intercept(route, captured, errors):
        request = route.request
        try:
            if not request.url.startswith(ORIGIN + "/"):
                await route.abort()
                return
            path = urlsplit(request.url).path
            if path.startswith("/api/"):
                payload = await asgi(app, request)
                captured[path] = json.loads(payload)
                await route.fulfill(body=payload, content_type="application/json")
            else:
                local = (site / (unquote(path).lstrip("/") or "index.html")).resolve()
                if not local.is_relative_to(site):
                    raise ValueError("Asset path is outside the local site")
                if local.is_file():
                    await route.fulfill(path=local)
                else:
                    await route.fulfill(status=404)
        except Exception as exc:
            errors.append(str(exc))
            await route.abort()

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel=channel, headless=not show)
        print("Browser", browser.version)

        @asynccontextmanager
        async def open_page():
            context = await browser.new_context(viewport={"width": 1280, "height": 800},
                                                service_workers="block", accept_downloads=True)
            errors, captured = [], {}

            async def handle(route):
                await intercept(route, captured, errors)

            try:
                await context.route("**/*", handle)
                page = await context.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.set_default_timeout(15_000)
                yield page, captured
                if errors:
                    raise RuntimeError(errors[:5])
            finally:
                if errors:
                    print(errors[:5], file=sys.stderr)
                await context.close()

        try:
            yield open_page
        finally:
            await browser.close()


async def open_history(page, rid):
    await page.locator("#btn-import-history").click()
    picker = page.locator("#select-csi-history")
    await picker.select_option(rid)
    await expect(picker).to_have_value(rid)
    await expect(page.locator("#csi-run-output")).to_contain_text("完整 CFR")
    await expect(page.locator("#csi-archive-state")).to_contain_text("基础几何")


async def review(args):
    from backend.studio_agent.results import review_document
    identity = dict(projectId=args.project, runId=args.run)
    model = review_document(args.workspace, identity)
    async with review_browser(args.site, args.workspace, args.channel, show=args.show) as open_page:
        async with open_page() as (page, captured):
            await page.goto(ORIGIN + "/")
            await page.locator("[data-studio-language]").select_option("zh")
            await page.locator("#project-menu-trigger").click()
            await page.locator("#input-import-project").set_input_files({
                "name": "studio-agent.json", "mimeType": "application/json", "buffer": json.dumps(model).encode()
            })
            await open_history(page, args.run)
            chart = page.locator("figure").filter(has_text="子载波响应")
            await expect(chart).to_contain_text("条路径")
            await chart.scroll_into_view_if_needed()
            run = captured[f"/api/projects/{args.project}/csi-runs/{args.run}"]["run"]
            if run["projectId"] != args.project or run["runId"] != args.run:
                raise RuntimeError("Studio selected a different run")
            print("Opened", args.project, "revision", run["agentSource"]["revision"], args.run, flush=True)
            if args.show:
                print("Temporary local review. Saving simulations is disabled. Close the window to finish.", flush=True)
                await page.wait_for_event("close", timeout=0)
            else:
                pixels = await page.screenshot()
                with args.screenshot.open("xb") as file:
                    file.write(pixels)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path, help="Existing production build")
    parser.add_argument("workspace", type=Path, help="Existing agent workspace with an exported project")
    parser.add_argument("project", help="projectId from studio_get_result")
    parser.add_argument("run", help="runId from studio_get_result")
    parser.add_argument("--channel", help="Existing browser, e.g. chrome")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--show", action="store_true", help="Keep the temporary window open until closed")
    action.add_argument("--screenshot", type=Path, help="Create a new PNG and close")
    asyncio.run(review(parser.parse_args()))
