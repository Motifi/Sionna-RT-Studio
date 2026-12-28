"""Optional real-solver browser check. Build the site first, then pass its directory."""
import argparse
import csv
from hashlib import sha256
import io
import json
import math
from pathlib import Path
import shutil
import socket
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from uuid import uuid4
import zipfile

import numpy as np
from PIL import Image
from playwright.sync_api import expect, sync_playwright

from verify_scene_workbench import ROOT, local_server, request
from verify_a3_window import verify_window, verify_initialization


def download(page, selector, output):
    with page.expect_download() as event:
        page.locator(selector).click()
    csv_file = event.value
    csv_file.save_as(output / csv_file.suggested_filename)
    text = csv_file.path().read_text(encoding="utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def expand(page, selector):
    details = page.locator(selector)
    if details.get_attribute("open") is None:
        details.locator("summary").first.click()


def check_model(page, archive=None):
    canvas = page.locator("#canvas-3d")
    expect(canvas).to_have_attribute("data-model-state", "ready", timeout=15_000)
    expect(canvas).to_have_attribute("data-model-bindings", "36")
    label = page.locator("#csi-archive-state")
    if archive:
        expect(label).to_contain_text(archive)
        expect(label).to_contain_text("详细外观" if "归档" in archive else "Detailed model")
    else:
        expect(label).to_have_count(0)


def scene_pixels(page):
    """The center of this fixed demo framing excludes the badge and legend."""
    canvas = page.locator("#canvas-3d")
    im = Image.open(io.BytesIO(canvas.screenshot(scale="css"))).convert("RGB")
    w, h = im.size
    return np.array(im.crop((w // 8, h // 4, 7 * w // 8, 4 * h // 5)), dtype=np.int16)


def changed_fraction(first, second):
    # Leave tolerance for labels, route markers and antialiasing.
    return np.mean(np.max(np.abs(first - second), axis=2) > 25)


def export_project(page):
    trigger = page.locator("#project-menu-trigger")
    if not page.locator("#btn-export-project").is_visible():
        trigger.click()
    with page.expect_download() as event:
        page.locator("#btn-export-project").click()
    project = json.loads(event.value.path().read_bytes())
    trigger.click()
    return project


def restore_project(page, data, count, *, legacy=False):
    page.locator("#project-menu-trigger").click()
    page.locator("#input-import-project").set_input_files({
        "name": "synthetic.json", "mimeType": "application/json", "buffer": json.dumps(data).encode()
    })
    notice = page.locator("#project-import-history")
    expect(notice).to_contain_text("项目 JSON 不包含")
    expect(notice).to_contain_text(f"{count} 次")
    expect(notice).to_contain_text("旧格式" if legacy else "当前预览")
    if count:
        expect(page.locator("#btn-import-history")).to_be_enabled()
    else:
        expect(page.locator("#btn-import-history")).to_have_count(0)
    page.locator("#project-menu-trigger").click()


def marker_center(canvas, target):
    # Locate an actual WebGL marker in the rendered frame. Its projection
    # depends on the viewport and camera, so no fixed screen point is assumed.
    im = Image.open(io.BytesIO(canvas.screenshot(scale="css"))).convert("RGB")
    # Exclude the overlaid color key at the bottom of the viewport.
    ys, xs = np.where((np.abs(np.array(im)[:-85] - target) < 6).all(axis=2))
    assert len(ys) >= 5, (target, len(ys))
    return {"x": float(np.median(xs)) + 0.5, "y": float(np.median(ys)) + 0.5}


def check_map(page, run, output):
    event = run["handover"]["events"][0]
    canvas = page.locator("#canvas-3d")
    expect(page.locator("#trajectory-map-legend")).to_be_visible()
    follow = page.locator("#trajectory-follow")
    expect(follow).to_have_value("fixed")
    follow.select_option("a3")
    selected = page.locator("#select-csi-tx")
    expect(selected).to_have_value(run["handover"]["servingTxIds"][0])
    center = marker_center(canvas, (106, 53, 163))
    canvas.hover(position=center)
    expect(page.locator("#trajectory-map-hover")).to_contain_text(f"#{event['stepIndex']+1}")
    play = page.locator("#btn-play-csi-trajectory")
    play.click()
    canvas.click(position=center)
    expect(play).to_have_attribute("aria-label", "播放轨迹")
    expect(page.locator("#input-csi-time")).to_have_value(str(event["stepIndex"]))
    expect(selected).to_have_value(event["toTxId"])
    expect(follow).to_have_value("a3")
    expect(page.locator("#csi-frequency-response")).to_be_visible()
    page.screenshot(path=output / "map.png")
    page.locator("#trajectory-chart").press("Home")
    expect(selected).to_have_value(event["fromTxId"])
    follow.select_option("best")
    page.locator("#trajectory-chart").press("End")
    last = max(run["steps"][-1]["perTx"], key=lambda link: link["receivedPowerDbm"])
    expect(selected).to_have_value(last["txId"])
    selected.select_option(event["fromTxId"])
    expect(follow).to_have_value("fixed")
    page.locator("#trajectory-chart").press("Home")
    rect = canvas.bounding_box()
    page.mouse.move(rect["x"] + center["x"], rect["y"] + center["y"])
    page.mouse.down()
    page.mouse.move(rect["x"] + center["x"] + 12, rect["y"] + center["y"] + 5, steps=4)
    page.mouse.move(rect["x"] + center["x"], rect["y"] + center["y"], steps=4)
    page.mouse.up()
    expect(page.locator("#input-csi-time")).to_have_value("0")


def check_stalled_trial(page):
    pending = []
    url = "**/csi-runs/*/handover*"
    page.route(url, lambda route: pending.append(route))
    export = page.locator("#trajectory-csv")
    with page.expect_request(url):
        page.locator("#btn-trial-a3").click()
        expect(export).to_be_disabled()
    expect(page.locator("#trajectory-a3 [role=status]")).to_be_visible()
    assert len(pending) == 1
    pending.pop().fulfill(status=503, json={"detail": "Trial temporarily unavailable"})
    expect(page.locator("#trajectory-a3 [role=alert]")).to_contain_text("Trial temporarily unavailable")
    expect(export).to_be_disabled()
    page.unroute(url)
    page.locator("#trajectory-a3 [role=alert] button").click()
    expect(page.locator("#trial-result")).to_be_visible()
    expect(export).to_be_enabled()
    page.locator("#btn-reset-trial").click()
    expect(export).to_be_enabled()


def check_path_profile(page, origin, run, project, output):
    count, sample, tx = max((link["numPaths"], i, link["txId"]) for i, step in enumerate(run["steps"])
                            for link in step["perTx"])
    query = urlencode(dict(projectId=project, sampleIndex=sample, txId=tx, rxId=run["rxIds"][0]))
    api = f"csi-runs/{run['runId']}/preview?{query}"
    brief = json.loads(request(origin, api))
    full = json.loads(request(origin, api + "&allPaths=true"))
    assert len(full["paths"]) == count and len(brief["paths"]) == 15 < count
    assert brief["morePathsAvailable"] and brief["paths"] == full["paths"][:15]
    assert brief["metrics"] == full["metrics"]
    page.locator("#input-csi-time").fill(str(sample))
    page.locator("#select-csi-tx").select_option(tx)
    expand(page, "#csi-path-inspector")
    expect(page.locator("#csi-path-count")).to_contain_text(f"15 / {count}")
    expect(page.locator("#csi-power-delay")).to_be_visible()
    page.locator("#btn-csi-all-paths").click()
    expect(page.locator("#csi-path-count")).to_contain_text(f"{count} / {count}")
    expect(page.locator("#csi-path-inspector summary")).to_contain_text(f"共 {count} 条路径")
    page.locator("#csi-delay-reference").select_option("excess")
    path_rows = download(page, "#btn-csi-paths-csv", output)
    assert len(path_rows) == count
    for rank, (row, path) in enumerate(zip(path_rows, full["paths"]), 1):
        assert int(row["power_rank"]) == rank
        assert int(row["sample_index"]) == sample and row["tx_id"] == tx
        assert row["path_id"] == path["id"] and int(row["total_paths"]) == count
        assert float(row["rss_dbm"]) == path["receivedPowerDbm"]
        assert float(row["excess_delay_ns"]) == path["delayNs"] - full["metrics"]["firstArrivalDelayNs"]
        assert float(row["rms_delay_ns"]) == full["metrics"]["rmsDelaySpreadNs"]
        assert float(row["doppler_hz"]) == path["dopplerHz"]
        assert json.loads(row["points_enu_m_json"]) == [[pt[k] for k in "xyz"] for pt in path["points"]]
    page.locator("#select-csi-path-order").select_option("power")
    page.locator("[data-profile-row='15']").click()
    expect(page.locator("#csi-ray-focus")).to_contain_text(full["paths"][15]["id"])
    expect(page.locator("#csi-path-details")).to_contain_text(f"{full['paths'][15]['distance']:.2f}")
    page.locator("#csi-power-delay").scroll_into_view_if_needed()
    page.screenshot(path=output / "paths.png")
    page.locator("#btn-csi-clear-focus").click()
    expect(page.locator("#csi-ray-focus")).to_have_count(0)
    page.locator("[data-profile-row='0']").click()
    expect(page.locator("#csi-ray-focus")).to_be_visible()
    page.locator("#trajectory-chart").press("Home")
    page.locator("#select-csi-tx").select_option(run["txIds"][0])
    expect(page.locator("#csi-ray-focus")).to_have_count(0)
    page.locator("#csi-path-inspector summary").first.click()
    print(f"Profile {count} rays · sample {sample} · {tx}", flush=True)
    return path_rows


def check_street_a3(rows):
    """Independent reference for this two-AP demo with one Street → Lobby transition."""
    times = np.array([float(row["time_s"]) for row in rows[::2]])
    street, lobby = np.array([float(row["rss_dbm"]) if row["rss_dbm"] else -np.inf
                              for row in rows]).reshape(-1, 2).T
    assert street[0] > lobby[0] and np.isfinite(np.maximum(street, lobby)).all()
    # Subtract the timestamp of the first point in each qualifying streak.
    qualifies = lobby > street + 3
    starts = qualifies & ~np.r_[False, qualifies[:-1]]
    first = np.maximum.accumulate(np.where(starts, np.arange(len(times)), 0))
    elapsed = np.where(qualifies, times - times[first], 0)
    for policy, ttt in (("a3", .16), ("trial", 5.12)):
        start = int(np.flatnonzero(elapsed + 1e-12 >= ttt)[0])
        assert [i for i, row in enumerate(rows[::2]) if row[policy + "_event"]] == [start]
        event = rows[2*start]
        assert event[policy + "_version"] == "3"
        assert int(event[policy + "_first_qualified_index"]) == first[start]
        assert abs(float(event[policy + "_first_qualified_s"]) - times[first[start]]) < 1e-9
        assert abs(float(event[policy + "_elapsed_ms"]) - elapsed[start]*1000) < 1e-6
        assert [row[policy + "_tx_id"] for row in rows[::2]] == (
            ["tx_urban"] * start + ["tx_lobby"] * (len(times) - start))
        values = np.r_[street[:start], lobby[start:]]
        assert np.allclose(values, [float(r[policy + "_rss_dbm"]) if r[policy + "_rss_dbm"] else -np.inf
                                    for r in rows[::2]])
    return np.mean(values >= -90)


def check_archive_trial(page, output, run):
    expand(page, "#trajectory-a3")
    page.locator("#btn-trial-a3").click()
    page.locator("#trial-ttt").fill("5120")
    expect(page.locator("#trial-result")).to_be_visible()
    recorded = run["handover"]["events"][0]["stepIndex"]
    expect(page.locator("#trajectory-a3")).to_contain_text("按运行暂存")
    page.locator("#trajectory-a3 ul").first.locator("button").first.click()
    expect(page.locator("#input-csi-time")).to_have_value(str(recorded))
    expect(page.locator("#trajectory-trial-serving")).to_contain_text("Street AP")
    expect(page.locator("#trajectory-trial-serving")).to_contain_text("无径")
    expect(page.locator("#trajectory-chart [data-policy=recorded]")).to_have_count(1)
    expect(page.locator("#trajectory-chart [data-policy=trial]")).to_have_count(1)
    page.locator("#trajectory-chart").scroll_into_view_if_needed()
    page.screenshot(path=output / "trial.png")
    rows = download(page, "#trajectory-csv", output)
    assert check_street_a3(rows) == .95
    assert all(r["trial_ttt_ms"] == "5120" and r["trial_hysteresis_db"] == "3" for r in rows)
    changed = next(int(r["sample_index"]) for r in rows if r["trial_event"])
    assert changed > recorded
    page.locator("#trajectory-a3 ul").last.locator("button").first.click()
    expect(page.locator("#input-csi-time")).to_have_value(str(changed))
    expect(page.locator("#trajectory-trial-serving")).to_contain_text("Lobby AP")
    primary = [r for r in rows if r["tx_id"] == run["txIds"][0]]
    passing = sum(bool(r["trial_rss_dbm"]) and float(r["trial_rss_dbm"]) >= -90 for r in primary)
    assert passing < len(primary)
    expect(page.locator("#trial-result tr").last.locator("td").last).to_have_text(f"{100 * passing / len(primary):.1f}%")
    print(f"Archived A3 switch moved {recorded} → {changed}, passing {passing}/{len(primary)} samples", flush=True)
    # Keep the two regression windows centered on #87 even though v3 moves the switch.
    assert changed == 87
    page.locator("#input-csi-time").fill("86")
    return 86


def check_focused_ray(page, origin, run, index, output):
    street, lobby = run["txIds"]
    query = urlencode(dict(projectId=run["projectId"], sampleIndex=index, txId=lobby, rxId=run["rxIds"][0]))
    full = json.loads(request(origin, f"csi-runs/{run['runId']}/preview?{query}&allPaths=true"))
    path = sorted(full["paths"], key=lambda p: -p["receivedPowerDbm"])[5]
    title = f"功率排名 #6 · ID {path['id']}"
    assert path["type"] == "Reflection"
    page.locator("#select-csi-tx").select_option(lobby)
    expand(page, "#csi-path-inspector")
    row = page.locator("[data-power-rank='6']")
    expect(row).to_contain_text(path["id"])
    row.click()
    page.locator("#btn-csi-all-paths").click()
    expect(page.locator("#csi-path-count")).to_contain_text(f"{len(full['paths'])} /")
    for order, reference in (("power", "excess"), ("delay", "absolute")):
        page.locator("#select-csi-path-order").select_option(order)
        page.locator("#csi-delay-reference").select_option(reference)
        expect(row).to_have_attribute("aria-pressed", "true")
        expect(row).to_contain_text(f"{path['receivedPowerDbm']:.2f}")
        for selector in ("#csi-profile-readout", "#csi-path-details", "#csi-ray-focus"):
            expect(page.locator(selector)).to_contain_text(title)
            expect(page.locator(selector)).to_contain_text(f"{path['receivedPowerDbm']:.2f}")
    expect(page.locator("#csi-path-details")).to_contain_text(f"{path['delayNs']:.3f}")
    page.locator("#csi-power-delay").scroll_into_view_if_needed()
    page.screenshot(path=output / "ray-identity.png")
    page.locator("#select-csi-tx").select_option(street)
    expect(page.locator("#csi-path-inspector")).to_contain_text("没有可解析路径")
    for selector in ("#csi-ray-focus", "#csi-path-details", "#csi-power-delay"):
        expect(page.locator(selector)).to_have_count(0)
    page.locator("#select-csi-tx").select_option(lobby)
    print(f"Sample #{index+1} · {title} · {len(full['paths'])} paths · zero-path AP cleared focus", flush=True)


def check_refinement(page, origin, history, run, center, submissions, output):
    project = export_project(page)
    times = run["timeSeconds"]
    center_time = times[center]
    panel = page.locator("#trajectory-refinement")
    expand(page, "#trajectory-refinement")
    expect(panel.locator("summary")).to_contain_text(f"#{center + 1}")
    expect(panel).to_contain_text("160 ms")
    expect(panel).to_contain_text("路径数量和 ID 可能变化")
    button = page.locator("#btn-run-refinement")
    estimate = page.locator("#refinement-estimate")
    for step, radius in [(160, 6), (80, 3)]:
        panel.locator(f"[data-refine-step='{step}']").click()
        expect(page.locator("#refine-radius")).to_have_value(str(radius))
        expect(estimate).to_contain_text("85 / 100")
        expect(estimate).to_contain_text("170 / 4096")
        expect(button).to_be_enabled()
    page.locator("#refine-radius").fill("6")
    expect(button).to_be_disabled()
    expect(estimate).to_contain_text("超出预算")
    page.locator("#btn-fit-refinement").click()
    expect(button).to_be_enabled()
    assert 3 <= float(page.locator("#refine-radius").input_value()) < 6
    page.locator("#refine-step").fill("")
    expect(button).to_be_disabled()
    panel.locator("[data-refine-step='160']").click()
    panel.scroll_into_view_if_needed()
    page.screenshot(path=output / "window.png")
    assert len(submissions) == 1
    assert len(json.loads(request(origin, history))) == 3
    button.click()
    result = page.locator("#trajectory-refined-result")
    try:
        expect(result).to_be_visible(timeout=120_000)
    except AssertionError:
        print(page.locator("#csi-preview-panel").inner_text()[:800], flush=True)
        raise
    expect(result).to_contain_text("局部精算结果")
    expect(result).to_contain_text(f"{center_time:.3f} s")
    check_model(page, "局部归档")
    expect(page.locator("#btn-refinement-parent")).to_contain_text(f"返回全程归档 #{center + 1}")
    assert len(submissions) == 2 and set(submissions[-1]) == {
        "parentRunId", "projectId", "centerSampleIndex", "sourceTimes", "targetIntervalMs",
    }
    runs = json.loads(request(origin, history))
    assert len(runs) == 4 and runs[0]["refinement"]["parentRunId"] == run["runId"]
    saved = json.loads(request(origin, f"{history}/{runs[0]['runId']}"))
    child = saved["run"]
    parent = json.loads(request(origin, f"{history}/{run['runId']}"))
    assert parent["run"] == run and child["runId"] != run["runId"]
    assert saved["snapshot"] == parent["snapshot"]
    assert child["trajectoryContext"] == run["trajectoryContext"]
    assert child["sceneId"] == run["sceneId"] and child["txIds"] == run["txIds"]
    assert child["execution"]["successfulPathSolverDispatches"] == 1 and child["execution"]["pairCount"] == 170
    assert child["handover"]["timeToTriggerMs"] == 160
    meta = child["refinement"]
    local = meta["localCenterIndex"]
    assert meta["centerSampleIndex"] == center and meta["targetIntervalMs"] == 160
    expect(result).to_contain_text(f"{meta['startDistanceM']:.2f} m")
    expect(result).to_contain_text("160 ms")
    expect(page.locator("#input-csi-time")).to_have_value(str(local))
    expect(page.locator("#select-csi-tx")).to_have_value(run["txIds"][1])
    assert child["rxPositions"][local] == run["rxPositions"][center]
    # Independent reference in Python, using the saved timeline and original 3D knots.
    left, right = center_time - 6, center_time + 6
    knots = [left, *[t for t in times if left < t < right], right]
    grid = [left]
    for start, end in zip(knots, knots[1:]):
        parts = math.ceil((end - start) / .16 - 1e-9)
        grid.extend(np.linspace(start, end, parts + 1)[1:])
    assert len(grid) == 85 and max(np.diff(grid)) <= .16 + 1e-10
    np.testing.assert_allclose(child["timeSeconds"], np.array(grid) - left, atol=1e-10, rtol=0)
    xyz = np.array(run["rxPositions"])[:, 0]
    expected = np.column_stack([np.interp(grid, times, axis) for axis in xyz.T])
    np.testing.assert_allclose(np.array(child["rxPositions"])[:, 0], expected, rtol=0, atol=1e-10)
    np.testing.assert_allclose(np.linalg.norm(np.array(child["rxVelocities"])[:, 0], axis=1), 5 / 3.6, atol=1e-8)
    assert export_project(page)["state"] == project["state"]
    rows = download(page, "#trajectory-csv", output)
    assert len(rows) == 170 and all(row["parent_run_id"] == run["runId"] for row in rows)
    assert all(not row["trial_ttt_ms"] and row["a3_ttt_ms"] == "160" for row in rows)
    np.testing.assert_allclose([float(row["parent_time_s"]) for row in rows[::2]], grid, rtol=0, atol=1e-10)
    np.testing.assert_allclose([float(row["parent_distance_m"]) for row in rows[::2]],
                               np.array(grid) * 5 / 3.6, rtol=0, atol=1e-8)
    result.scroll_into_view_if_needed()
    page.screenshot(path=output / "refined.png")
    copy = page.locator("#btn-use-parent-trial")
    expect(copy).to_be_in_viewport()
    assert copy.bounding_box()["y"] < page.locator("#trajectory-chart").bounding_box()["y"]
    expand(page, "#trajectory-a3")
    for event in child["handover"]["events"]:
        expect(page.locator("#trajectory-a3")).to_contain_text(f"全程 {meta['startTimeS'] + event['timeS']:.3f} s")
    # Copy settings deliberately. The local RSS and local A3 initialization own the result.
    expect(copy).to_contain_text("5120 ms")
    expect(page.locator("#trial-result")).to_have_count(0)
    copy.click()
    expect(page.locator("#trial-ttt")).to_have_value("5120")
    expect(page.locator("#trajectory-a3")).to_contain_text("与全程试算参数一致")
    expect(page.locator("#trial-result")).to_be_visible()
    expect(page.locator("#trial-result")).to_be_in_viewport()
    reference = json.loads(request(origin, f"csi-runs/{child['runId']}/handover?projectId={project['projectId']}",
                                   {"hysteresisDb": 3, "timeToTriggerMs": 5120, "pingPongWindowS": 1}))
    copied = download(page, "#trajectory-csv", output)
    rate = check_street_a3(copied)
    expect(page.locator("#trial-result tr").last.locator("td").last).to_have_text(f"{100 * rate:.1f}%")
    assert all(row["a3_ttt_ms"] == "160" and row["trial_ttt_ms"] == "5120" for row in copied)
    assert [row["trial_tx_id"] for row in copied[::2]] == [v or "" for v in reference["servingTxIds"]]
    assert [int(row["sample_index"]) for row in copied[::2] if row["trial_event"]] == [
        event["stepIndex"] for event in reference["events"]]
    for event in reference["events"]:
        expect(page.locator("#trial-events")).to_contain_text(f"全程 {meta['startTimeS'] + event['timeS']:.3f} s")
    if not reference["events"]:
        expect(page.locator("#trial-events")).to_contain_text("本区间未观察到切换")
    page.locator("#trial-result").scroll_into_view_if_needed()
    page.screenshot(path=output / "local-trial.png")
    print(f"Local 5120 ms trial · {reference['events']} · {page.locator('#trial-result tr').last.inner_text()}", flush=True)
    verify_window(page, run, child, output)
    expect(page.locator("#trial-result")).to_be_visible()
    expect(copy).to_be_visible()
    page.locator("#btn-refinement-parent").click()
    expect(page.locator("#select-csi-history")).to_have_value(run["runId"])
    expect(page.locator("#input-csi-time")).to_have_value(str(center))
    expect(page.locator("#trajectory-refinement")).to_be_visible()
    check_model(page, "全程归档")
    expect(page.locator("#trial-ttt")).to_have_value("5120")
    expect(page.locator("#trial-result tr").last.locator("td").last).to_have_text("95.0%")
    page.locator("#select-csi-history").select_option(child["runId"])
    expect(page.locator("#trial-ttt")).to_have_value("640")
    copy.click()
    expect(page.locator("#trial-ttt")).to_have_value("5120")
    expect(page.locator("#trial-result")).to_be_visible()
    page.locator("#btn-reset-trial").click()
    expect(page.locator("#trial-result")).to_have_count(0)
    expect(copy).to_be_visible()
    page.locator("#btn-compare-a3-window").click()
    expect(page.locator("#a3-window-result")).to_contain_text("TTT 160 ms")
    expect(page.locator("#window-switches")).to_contain_text("60.842")
    page.locator("#btn-refinement-parent").click()
    expect(page.locator("#trial-ttt")).to_have_value("5120")
    expect(page.locator("#trial-result")).to_be_visible()
    assert len(submissions) == 2 and json.loads(request(origin, history)) == runs
    assert export_project(page)["state"] == project["state"]
    print(f"Refined #{center+1} · {left:.3f}–{right:.3f}s · {len(grid)} points · "
          f"{1000 * max(np.diff(grid)):.3f}ms max · A3 {child['handover']['events']}", flush=True)


def check_live_return(page, history, child, project, pixels, output):
    check_model(page, "Local archive")
    back = page.locator("#btn-return-current-csi")
    expect(back).to_contain_text("#87")
    expect(page.locator("#select-csi-tx")).to_have_value(child["txIds"][1])
    copy = page.locator("#btn-use-parent-trial")
    expect(copy).to_be_visible()
    expect(page.locator("#trial-result")).to_have_count(0)
    for width in (1024, 390):
        page.set_viewport_size({"width": width, "height": 850})
        for selector in (".studio-toolbar", "#csi-archive-state", "#trajectory-refined-result", "#trajectory-a3", "#btn-use-parent-trial"):
            assert page.locator(selector).evaluate("el => el.scrollWidth <= el.clientWidth + 1"), (selector, width)
        copy.scroll_into_view_if_needed()
        page.screenshot(path=output / f"archive-{width}.png")
    page.set_viewport_size({"width": 1440, "height": 960})
    copy.click()
    for selector, value in [("ttt", "5120"), ("hysteresis", "3.5"), ("window", "2.5")]:
        expect(page.locator(f"#trial-{selector}")).to_have_value(value)
    expect(page.locator("#trial-events")).to_contain_text("No handover observed in this window")
    expect(page.locator("#trial-result tr").nth(1).locator("td").last).to_have_text("0")
    local = scene_pixels(page)
    page.locator("#btn-refinement-parent").click()
    check_model(page, "Full route archive")
    expect(page.locator("#input-csi-time")).to_have_value("86")
    expect(page.locator("#select-csi-tx")).to_have_value(child["txIds"][1])
    expect(page.locator("#trial-ttt")).to_have_value("5120")
    parent = scene_pixels(page)
    page.screenshot(path=output / "parent-return.png")
    # A failed read and a late response after close must never replace this view.
    picker = page.locator("#select-csi-history")
    endpoint = f"**/api/{history}/{child['runId']}"
    page.route(endpoint, lambda route: route.fulfill(status=503, json={"detail": "Test archive offline"}))
    picker.select_option(child["runId"])
    expect(page.locator(".studio-results").get_by_text("Test archive offline")).to_be_visible()
    check_model(page, "Full route archive")
    expect(page.locator("#input-csi-time")).to_have_value("86")
    page.unroute(endpoint)
    delayed = []
    page.route(endpoint, lambda route: delayed.append(route))
    picker.select_option(child["runId"])
    expect(page.locator(".studio-results").get_by_text("Reading runs…")).to_be_visible()
    back.click()
    expect(page.locator("#csi-archive-state")).to_have_count(0)
    with page.expect_response(endpoint) as response:
        delayed.pop().continue_()
    response.value.finished()
    page.unroute(endpoint)
    check_model(page)
    expect(page.locator("#input-csi-time")).to_have_value("86")
    expect(page.locator("#select-csi-tx")).to_have_value(child["txIds"][1])
    expect(page.locator("#trial-ttt")).to_have_value("5120")
    expect(picker).to_have_value("")
    assert export_project(page)["state"] == project["state"]
    differences = [changed_fraction(pixels, frame) for frame in (local, parent, scene_pixels(page))]
    assert max(differences) < .06, differences
    print("Rendered model · changed pixels (local, full, live) " + ", ".join(f"{d:.2%}" for d in differences), flush=True)
    # A saved and live view can have the very same run ID. A history playback
    # timer must not advance the live selection after leaving the archive.
    picker.select_option(child["refinement"]["parentRunId"])
    check_model(page, "Full route archive")
    page.locator("#input-csi-time").fill("6")
    play = page.locator("#btn-play-csi-trajectory")
    play.click()
    expect(play).to_have_attribute("aria-label", "Pause trajectory")
    back.click()
    expect(play).to_have_attribute("aria-label", "Play trajectory", timeout=2000)
    expect(page.locator("#input-csi-time")).to_have_value("86")
    expect(page.locator("#select-csi-tx")).to_have_value(child["txIds"][1])


def check_return_during_job(page, origin, history, parent_id):
    """Hold a real job acknowledgement while the user exits to the same live run."""
    picker = page.locator("#select-csi-history")
    picker.select_option(parent_id)
    check_model(page, "Full route archive")
    page.locator("#input-csi-time").fill("86")
    page.locator("#trial-hysteresis").fill("3")
    page.locator("#trial-window").fill("1")
    expect(page.locator("#trial-result")).to_be_visible()
    expand(page, "#trajectory-refinement")
    times = json.loads(request(origin, f"{history}/{parent_id}"))["run"]["timeSeconds"]
    page.locator("#refine-step").fill("160")
    page.locator("#refine-radius").fill(str(times[86] - times[82]))
    expect(page.locator("#refinement-estimate")).to_contain_text("63.002")
    endpoint = "**/api/simulation-jobs/csi/refine*"
    waiting = []
    page.route(endpoint, lambda route: waiting.append(route))
    with page.expect_request(endpoint):
        page.locator("#btn-run-refinement").click()
    expect(page.locator("#btn-run-refinement")).to_be_disabled()
    held = waiting.pop()
    response = held.fetch()
    assert response.status == 202
    page.locator("#btn-return-current-csi").click()
    expect(picker).to_have_value("")
    held.fulfill(response=response)
    page.unroute(endpoint)
    expect(picker.locator("option")).to_have_count(4, timeout=120_000)
    expect(page.get_by_text("Local result saved to CSI run history.")).to_be_visible()
    check_model(page)
    expect(page.locator("#input-csi-time")).to_have_value("86")
    expect(page.locator("#select-csi-tx")).to_have_value("tx_lobby")
    expect(picker).to_have_value("")
    latest = json.loads(request(origin, history))[0]
    assert latest["refinement"]["parentRunId"] == parent_id
    verify_initialization(page, latest["runId"])
    print("PASS: returning during refinement saves the new result without navigating away", flush=True)


def make_test_archive(project_dir, source, legacy):
    """Clone a generated demo in this test's temporary server, never modify the source."""
    ident = uuid4().hex
    folder = project_dir / ident
    asset = "appearance.json.gz"
    shutil.copytree(project_dir / source, folder, ignore=shutil.ignore_patterns(asset))
    index = json.loads((folder / "index.json").read_bytes())
    index["runId"] = ident
    for name in ("summary.json", "manifest.json"):
        path = folder / name
        doc = json.loads(path.read_bytes())
        doc["runId"] = ident
        path.write_text(json.dumps(doc))
        index["files"][name] = sha256(path.read_bytes()).hexdigest()
    if legacy:
        index.pop("appearance")
        index["files"].pop(asset)
    else:
        (folder / asset).write_bytes(b"test corruption")
    (folder / "index.json").write_text(json.dumps(index))
    return ident


def check_archive_fallbacks(page, origin, output, project, runs_dir, parent_id, pixels):
    project_id = project["projectId"]
    history = f"projects/{project_id}/csi-runs"
    project_dir = runs_dir / project_id
    legacy = make_test_archive(project_dir, parent_id, True)
    damaged = make_test_archive(project_dir, parent_id, False)
    original = {p: sha256(p.read_bytes()).digest() for p in project_dir.rglob("*") if p.is_file()}
    page.reload()
    page.locator("[data-studio-language]").select_option("zh")
    picker = page.locator("#select-csi-history")
    expect(picker.locator("option")).to_have_count(6)
    check_model(page)
    # A client-side decoder failure is different from an old or damaged file.
    def failed_decode(route):
        data = route.fetch().json()
        data["snapshot"]["visual"]["glb"] = "broken"
        route.fulfill(json=data)
    page.route(f"**/api/{history}/{parent_id}", failed_decode, times=1)
    picker.select_option(parent_id)
    expect(page.locator("#canvas-3d")).to_have_attribute("data-model-state", "incomplete")
    expect(page.locator("#csi-archive-state")).to_contain_text("外观加载不完整")
    page.locator("#btn-return-current-csi").click()
    check_model(page)
    for ident, reason in ((damaged, "外观文件不可用"), (legacy, "旧记录未保存详细外观")):
        picker.select_option(ident)
        expect(page.locator("#csi-archive-state")).to_contain_text(reason)
        expect(page.locator("#canvas-3d")).to_have_attribute("data-model-state", "geometry")
        expect(page.locator("#canvas-3d")).to_have_attribute("data-model-bindings", "0")
        page.locator("#input-csi-time").fill("86")
        page.locator("#select-csi-tx").select_option("tx_lobby")
        expect(page.locator("#trajectory-best")).to_contain_text("Lobby AP")
        assert changed_fraction(pixels, scene_pixels(page)) > .12
        with zipfile.ZipFile(io.BytesIO(request(origin, f"csi-runs/{ident}/export?projectId={project_id}", {}))) as z:
            assert sha256(z.read("csi.npz")).digest() == original[project_dir / ident / "csi.npz"]
    page.screenshot(path=output / "legacy.png")
    expand(page, "#trajectory-refinement")
    page.locator("#btn-run-refinement").click()
    expect(page.locator("#trajectory-refined-result")).to_be_visible(timeout=120_000)
    expect(page.locator("#csi-archive-state")).to_contain_text("局部归档")
    expect(page.locator("#csi-archive-state")).to_contain_text("旧记录未保存详细外观")
    child = json.loads(request(origin, history))[0]
    assert child["refinement"]["parentRunId"] == legacy
    assert not (project_dir / child["runId"] / "appearance.json.gz").exists()
    page.locator("#btn-refinement-parent").click()
    expect(page.locator("#input-csi-time")).to_have_value("86")
    expect(page.locator("#csi-archive-state")).to_contain_text("全程归档")
    page.locator("#btn-return-current-csi").click()
    check_model(page)
    expect(page.locator("#input-csi-time")).to_have_count(0)
    assert export_project(page)["state"] == project["state"]
    assert all(sha256(p.read_bytes()).digest() == digest for p, digest in original.items())
    print("PASS: same-scene fallback, corrupt and old archives, export, legacy refinement, unchanged sources", flush=True)


def check_full_output(page, origin, restart, output, runs_dir):
    """Use a second clean browser context for the default CFR and live (not reopened) path."""
    page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(origin)
    page.locator("#nav-btn-preview").click()
    expand(page, "#experiment-presets")
    page.locator("#btn-load-example-trajectory").click()
    expect(page.locator("#select-csi-output")).to_have_value("cir_cfr")
    run_button = page.locator("#btn-run-csi-trajectory")
    expect(run_button).to_be_enabled()
    run_button.click()
    expect(page.locator("#input-csi-time")).to_be_visible(timeout=120_000)
    page.locator("#input-csi-time").fill("86")
    page.locator("#select-csi-tx").select_option("tx_lobby")
    expand(page, "#trajectory-a3")
    page.locator("#btn-trial-a3").click()
    page.locator("#trial-hysteresis").fill("3.5")
    page.locator("#trial-window").fill("2.5")
    page.locator("#trial-ttt").fill("5120")
    expect(page.locator("#trial-result")).to_be_visible()
    check_model(page)
    pixels = scene_pixels(page)
    expand(page, "#trajectory-refinement")
    project = export_project(page)
    history = f"projects/{project['projectId']}/csi-runs"
    parent_id = json.loads(request(origin, history))[0]["runId"]
    estimate = page.locator("#refinement-estimate")
    expect(estimate).to_contain_text("CFR 1.33 MiB")
    expect(estimate).to_contain_text("170 / 4096")
    panel = page.locator("#trajectory-refinement")
    panel.locator("[data-refine-step='80']").click()
    expect(estimate).to_contain_text("85 / 100")
    page.locator("[data-studio-language]").select_option("en")
    for width in (1024, 390):
        page.set_viewport_size({"width": width, "height": 850})
        for selector in ("#trajectory-sampling-advice", "#trajectory-refinement", "#refinement-estimate"):
            assert page.locator(selector).evaluate("el => el.scrollWidth <= el.clientWidth + 1"), (selector, width)
        panel.scroll_into_view_if_needed()
        page.screenshot(path=output / f"window-{width}.png")
    page.set_viewport_size({"width": 1440, "height": 960})
    # Exercise recovered errors without sending a bad request to the solver.
    endpoint = "**/api/simulation-jobs/csi/refine*"
    page.route(endpoint, lambda route: route.fulfill(status=400, json={"detail": "Synthetic window error"}))
    page.locator("#btn-run-refinement").click()
    expect(page.locator("#csi-preview-panel [role=alert]")).to_contain_text("Synthetic window error")
    assert len(json.loads(request(origin, history))) == 1
    expect(page.locator("#input-csi-time")).to_have_value("86")
    page.unroute(endpoint)
    page.locator("#btn-run-refinement").click()
    expect(page.locator("#trajectory-refined-result")).to_be_visible(timeout=120_000)
    listing = json.loads(request(origin, history))
    assert len(listing) == 2 and listing[1]["runId"] == parent_id
    ident = listing[0]["runId"]
    child = json.loads(request(origin, f"{history}/{ident}"))["run"]
    assert child["shape"] == [85, 1, 1, 2, 16, 64] and child["output"] == "cir_cfr"
    assert child["refinement"]["targetIntervalMs"] == 80
    assert max(np.diff(child["timeSeconds"])) <= .08 + 1e-10
    check_live_return(page, history, child, project, pixels, output)
    check_return_during_job(page, origin, history, parent_id)
    assert export_project(page)["state"] == project["state"]
    page.wait_for_function("document.documentElement.dataset.projectSaveState === 'saved'")
    assert restart() == origin
    page.reload()
    expect(page.locator("#select-csi-history")).to_be_visible()
    page.locator("#select-csi-history").select_option(ident)
    expect(page.locator("#trajectory-refined-result")).to_contain_text(parent_id[:8])
    check_model(page, "Local archive")
    expect(page.locator("#trial-ttt")).to_have_count(0)
    expect(page.locator("#btn-use-parent-trial")).to_have_count(0)
    expect(page.locator("#input-csi-time")).to_have_value(str(child["refinement"]["localCenterIndex"]))
    expect(page.locator("#select-csi-tx")).to_have_value(child["txIds"][1])
    saved = json.loads(request(origin, f"{history}/{ident}"))["run"]
    assert child == saved
    with zipfile.ZipFile(io.BytesIO(request(origin, f"csi-runs/{ident}/export?projectId={project['projectId']}", {}))) as z:
        assert json.loads(z.read("manifest.json"))["refinement"] == child["refinement"]
        with np.load(io.BytesIO(z.read("csi.npz"))) as data:
            assert list(data["h_freq"].shape) == child["shape"]
            np.testing.assert_array_equal(data["time_seconds"], child["timeSeconds"])
    page.locator("#btn-refinement-parent").click()
    expect(page.locator("#input-csi-time")).to_have_value("86")
    check_model(page, "Full route archive")
    check_archive_fallbacks(page, origin, output, project, runs_dir, parent_id, pixels)
    assert not errors, errors
    print(f"PASS: full CFR · 80ms target · {1000*max(np.diff(child['timeSeconds'])):.3f}ms max · "
          "live, errors, restart, origin and exact NPZ", flush=True)


def verify(page, restart, output):
    origin = restart()
    page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
    faults = []
    submissions = []
    page.on("pageerror", lambda error: faults.append(str(error)))
    page.on("request", lambda req: submissions.append(req.post_data_json)
            if req.method == "POST" and "/api/simulation-jobs/csi" in req.url else None)
    page.goto(origin)
    backup = export_project(page)
    page.locator("#nav-btn-preview").click()
    expand(page, "#experiment-presets")
    page.locator("#btn-load-example-trajectory").click()
    expect(page.locator("#btn-run-csi-trajectory")).to_be_enabled()
    preflight = page.locator("#csi-actual-trajectory-sampling")
    expect(preflight).to_contain_text("99/99")
    expect(preflight).to_contain_text("200 / 4096")
    for token in ("152", "472", "68.75 m", "22.00 m", "局部精算"):
        expect(preflight).to_contain_text(token)
    estimate = preflight.inner_text()
    preflight.scroll_into_view_if_needed()
    page.screenshot(path=output / "preflight.png")
    page.locator("#select-csi-output").select_option("cir")
    page.locator("#btn-run-csi-trajectory").click()
    expect(page.locator("#input-csi-time")).to_be_visible(timeout=180_000)
    assert len(submissions) == 1
    config = submissions[0]
    assert len(config["sceneVisual"]["bindings"]) == 36
    check_model(page)
    project = config["projectId"]
    history = f"projects/{project}/csi-runs"
    ident = json.loads(request(origin, history))[0]["runId"]
    assert backup["projectId"] == project
    def artifact():
        with zipfile.ZipFile(io.BytesIO(request(origin, f"csi-runs/{ident}/export?projectId={project}", {}))) as archive:
            assert "extra-paths.zip" not in archive.namelist()
            assert "appearance.json.gz" not in archive.namelist()
            assert "sceneVisual" not in json.loads(archive.read("request.json"))
            return sha256(archive.read("csi.npz")).hexdigest()
    digest = artifact()
    detail = json.loads(request(origin, f"{history}/{ident}"))
    assert detail["snapshot"]["appearance"] == "model"
    assert detail["snapshot"]["visual"] == config["sceneVisual"]
    run = detail["run"]
    assert run["output"] == "cir" and len(run["txIds"]) == 2
    positions = [p[0] for p in run["rxPositions"]]
    controls = [(-47, -8.5), (-19, -8.5), (16, -8.5), (16, 11), (16, 19), (24, 19), (24, 25)]
    assert all([x, y] in [p[:2] for p in positions] for x, y in controls)
    legs = list(zip(positions, positions[1:]))
    assert abs(sum(math.dist(a[:2], b[:2]) for a, b in legs) - 104.5) < 1e-8
    duration = run["timeSeconds"][-1]
    max_ms = 1000 * max(b - a for a, b in zip(run["timeSeconds"], run["timeSeconds"][1:]))
    assert f"{duration:.2f}" in estimate and f"{max_ms:.1f}" in estimate
    assert f"{sum(math.dist(a, b) for a, b in legs):.2f}" in estimate
    print(f"Traced {len(run['steps'])} samples for {run['rxIds'][0]}", flush=True)
    diagnostics = page.locator("#trajectory-diagnostics")
    expect(diagnostics).to_be_visible()
    diagnostics.scroll_into_view_if_needed()
    page.screenshot(path=output / "live.png")
    check_map(page, run, output)
    path_rows = check_path_profile(page, origin, run, project, output)
    original = download(page, "#trajectory-csv", output)
    assert len(original) == 2 * len(run["steps"])
    for row in original:
        i = int(row["sample_index"])
        link = next(link for link in run["steps"][i]["perTx"] if link["txId"] == row["tx_id"])
        assert row["run_id"] == ident and float(row["time_s"]) == run["timeSeconds"][i]
        assert [float(row[k]) for k in ("east_m", "north_m", "up_m")] == run["rxPositions"][i][0]
        assert int(row["path_count"]) == link["numPaths"]
        for metric, field in (("rss_dbm", "tx_status"), ("best_dbm", "best_status")):
            power = row[metric]
            assert row[field] == ("no_path" if not power else "pass" if float(power) >= -90 else "weak")
        if link["numPaths"]:
            assert float(row["rss_dbm"]) == link["receivedPowerDbm"]
        else:
            assert row["rss_dbm"] == row["rms_delay_ns"] == row["los"] == ""
    # The chart and the normal controls share one sample selection.
    chart = page.locator("#trajectory-chart")
    chart.press("End")
    expect(page.locator("#input-csi-time")).to_have_value(str(len(run["steps"]) - 1))
    page.locator("#btn-play-csi-trajectory").click()
    expect(page.locator("#btn-play-csi-trajectory")).to_have_attribute("aria-label", "暂停轨迹")
    chart.click(position={"x": chart.bounding_box()["width"] * 0.6, "y": 50})
    expect(page.locator("#btn-play-csi-trajectory")).to_have_attribute("aria-label", "播放轨迹")
    assert 0 < int(page.locator("#input-csi-time").input_value()) < len(run["steps"]) - 1
    page.locator("#trajectory-threshold").fill("-1")
    expect(page.locator("#trajectory-passed")).to_contain_text("0.0%")
    expect(page.locator("#trajectory-map-legend")).to_contain_text("弱覆盖 100")
    expand(page, "#trajectory-gaps")
    page.locator("[data-gap-start]").first.click()
    expect(page.locator("#input-csi-time")).to_have_value("0")
    page.locator("#trajectory-worst").click()
    weakest = min((float(row["best_dbm"]), int(row["sample_index"]), row["best_tx_id"])
                  for row in original if row["best_dbm"])
    expect(page.locator("#input-csi-time")).to_have_value(str(weakest[1]))
    expect(page.locator("#select-csi-tx")).to_have_value(weakest[2])
    page.locator("#trajectory-threshold").fill("-90")
    expand(page, "#trajectory-a3")
    check_stalled_trial(page)
    page.locator("#btn-trial-a3").click()
    page.locator("#trial-ttt").fill("0")
    page.locator("#trial-hysteresis").fill("0")
    expect(page.locator("#trial-result")).to_be_visible()
    trial = download(page, "#trajectory-csv", output)
    assert all(row["trial_ttt_ms"] == "0" and row["trial_hysteresis_db"] == "0" for row in trial)
    assert [row["a3_tx_id"] for row in trial] == [row["a3_tx_id"] for row in original]
    assert len(submissions) == 1 and len(json.loads(request(origin, history))) == 1
    page.locator("#btn-reset-trial").click()
    expect(page.locator("#trial-result")).to_have_count(0)
    # A saved CIR-only run and a full CFR run with a modified deployment.
    changed = {**config, "output": "cir_cfr", "txs": [{**tx, "powerDbm": tx["powerDbm"] - 5} for tx in config["txs"]]}
    changed.pop("sceneVisual")
    second = json.loads(request(origin, "csi-runs", changed))
    mismatch = json.loads(request(origin, "csi-runs", {**config, "freqGhz": config["freqGhz"] + 1}))
    assert restart() == origin
    page.reload()
    restore_project(page, {**backup, "schemaVersion": 4}, 0, legacy=True)
    assert export_project(page)["projectId"] != project
    restore_project(page, {**backup, "projectId": str(uuid4())}, 0)
    restore_project(page, backup, 3)
    restored = export_project(page)
    assert restored["projectId"] == project and restored["state"] == backup["state"]
    assert digest == artifact()
    expect(page.locator("#input-csi-time")).to_have_count(0)
    page.locator("#project-menu-trigger").click()
    page.locator("#input-import-project").set_input_files({
        "name": "synthetic.json", "mimeType": "application/json", "buffer": json.dumps(backup).encode()
    })
    page.locator("#btn-import-history").click()
    picker = page.locator("#select-csi-history")
    expect(picker).to_be_visible()
    picker.select_option(ident)
    expect(diagnostics).to_be_visible()
    check_model(page, "全程归档")
    assert download(page, "#trajectory-csv", output) == original
    assert check_path_profile(page, origin, run, project, output) == path_rows
    center = check_archive_trial(page, output, run)
    check_focused_ray(page, origin, run, center, output)
    assert len(submissions) == 1 and len(json.loads(request(origin, history))) == 3
    check_refinement(page, origin, history, run, center, submissions, output)
    assert digest == artifact()
    expand(page, "#trajectory-comparison")
    page.locator("#btn-set-trajectory-a").click()
    picker.select_option(second["runId"])
    expect(page.locator("#csi-run-output")).to_contain_text("完整 CFR")
    expect(page.locator("#csi-archive-state")).to_contain_text("基础几何")
    expect(page.locator("#canvas-3d")).to_have_attribute("data-model-state", "geometry")
    expect(page.locator("#trajectory-trial-serving")).to_have_count(0)
    expand(page, "#trajectory-comparison")
    expect(page.locator("#trajectory-selected-comparison")).to_contain_text("Street AP")
    expect(page.locator("#trajectory-selected-comparison")).to_contain_text("-5.00 dB")
    compared = download(page, "#trajectory-comparison-csv", output)
    assert len(compared) == len(run["steps"])
    assert all(row["run_id_a"] == ident and row["run_id_b"] == second["runId"] for row in compared)
    assert any(row["delta_db"] for row in compared)
    assert all(abs(float(row["delta_db"]) + 5) < 1e-3 for row in compared if row["delta_db"])
    page.locator("[data-studio-language]").select_option("en")
    for width in (1024, 390):
        page.set_viewport_size({"width": width, "height": 850})
        page.locator("#trajectory-comparison-csv").scroll_into_view_if_needed()
        assert diagnostics.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        page.screenshot(path=output / f"compare-{width}.png")
    picker.select_option(mismatch["runId"])
    expect(page.locator("#csi-run-output")).to_contain_text("CIR only")
    expand(page, "#trajectory-comparison")
    expect(page.locator("#trajectory-mismatch")).to_be_visible()
    expect(page.locator("#trajectory-comparison-csv")).to_have_count(0)
    page.set_viewport_size({"width": 1440, "height": 960})
    page.locator("[data-studio-language]").select_option("zh")
    restore_project(page, backup, 4)
    page.wait_for_function("document.documentElement.dataset.projectSaveState === 'saved'")
    restored = export_project(page)
    assert restored["state"] == backup["state"] and restored["projectId"] == project
    page.locator("#nav-btn-preview").click()
    picker.select_option(ident)
    expect(page.locator("#trajectory-comparison summary")).to_contain_text("A / B")
    expect(page.locator("#trial-ttt")).to_have_count(0)
    assert digest == artifact()
    assert not faults, faults
    print("PASS: real run, chart, gaps, A3 trial, CSV, restart, comparison, incompatible run")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--channel", help="Installed browser channel, e.g. chrome")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as tmp, socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{probe.getsockname()[1]}"
        probe.close()
        runtime = Path(tmp)
        shutil.copytree(args.site, runtime / "site")
        shutil.copytree(ROOT / "backend", runtime / "backend", ignore=shutil.ignore_patterns("tests", "__pycache__"))
        shutil.copy(ROOT / "desktop" / "studio_server.py", runtime)
        with local_server(origin, runtime, runtime) as restart, sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel=args.channel)
            page = browser.new_page(viewport={"width": 1440, "height": 960}, accept_downloads=True)
            try:
                verify(page, restart, args.output)
                page.context.close()
                page = browser.new_page(viewport={"width": 1440, "height": 960}, accept_downloads=True)
                check_full_output(page, origin, restart, args.output, runtime / "runs")
            except Exception:
                page.screenshot(path=args.output / "failure.png")
                shutil.copyfile(runtime / "server-1.log", args.output / "failure.log")
                raise
            finally:
                browser.close()


if __name__ == "__main__":
    main()
