"""Browser acceptance of paired A3 replay in the temporary trajectory demo."""
import math

from playwright.sync_api import expect


def verify_control_clocks(parent, child, report):
    """Independent two-AP demo reference. Check each control from the measured RSS."""
    def samples(run, offset):
        for t, step in zip(run["timeSeconds"], run["steps"], strict=True):
            rss = {link["txId"]: link["receivedPowerDbm"] if link["numPaths"] else -math.inf
                   for link in step["perTx"]}
            yield (offset + t, rss["tx_urban"], rss["tx_lobby"])

    def trigger(rows):
        # One Street → Lobby transition, no all-AP outage in this fixture.
        assert rows[0][1] > rows[0][2]
        first = None
        for i, (t, street, lobby) in enumerate(rows):
            assert max(street, lobby) > -math.inf
            if lobby <= street + 3:
                first = None
            elif first is None:
                first = t
            elif t - first >= 5.12:
                return t, first, rows[i-1][0]
        raise AssertionError("No qualifying switch")

    start, end = report["startTimeS"], report["endTimeS"]
    full = list(samples(parent, 0))
    dense = list(samples(child, start))
    prefix = [r for r in full if r[0] < start]
    retained = {t for t, _, _ in full if start <= t <= end}
    shared = [r for r in dense if r[0] in retained]
    sparse = [r for r in dense if r[0] in retained | {start, end}]
    assert (len(prefix), len(shared), len(sparse), len(dense)) == (78, 17, 19, 85)
    # Replace RSS first, then add endpoints, then densify. For this window
    # neither RSS differences at the anchors nor endpoint insertion moves the switch.
    assert trigger(full)[0] == trigger(prefix + shared)[0] == trigger(prefix + sparse)[0]
    for key, rows in (("full", full), ("local", dense), ("denseHistory", prefix + dense),
                      ("sparseHistory", prefix + sparse), ("sparseReset", sparse)):
        t, first, previous = trigger(rows)
        event, = report[key]["events"]
        assert (event["from"], event["to"]) == ("tx_urban", "tx_lobby")
        assert abs(event["timeS"] - t) < 1e-9 and abs(event["creditedFromS"] - first) < 1e-9
        assert abs(event["firstQualifiedS"] - first) < 1e-9
        assert abs(event["elapsedMs"] - (t-first) * 1000) < 1e-6
        assert abs(event["previousMs"] - (previous-first) * 1000) < 1e-6
        assert sum((a if ts < t else b) >= -90 for ts, a, b in rows if ts in retained) == (
            13 if key in ("local", "denseHistory") else 12)


def verify_window(page, parent, child, output):
    button = page.locator("#btn-compare-a3-window")
    expect(button).to_be_visible()
    endpoint = f"**/api/projects/{child['projectId']}/csi-runs/{child['runId']}/handover-window"
    # A failed request should not hide the existing trial or break CSV export.
    page.route(endpoint, lambda route: route.fulfill(status=409, json={"detail": "test mismatch"}), times=1)
    button.click()
    expect(page.locator("#a3-window [role=alert]")).to_contain_text("对齐")
    expect(page.locator("#trajectory-csv")).to_be_enabled()
    with page.expect_response(endpoint) as response:
        page.locator("#btn-retry-a3-window").click()
    reply = response.value.json()
    assert reply["parentRunId"] == parent["runId"] and reply["localRunId"] == child["runId"]
    assert reply["policy"] == {"timeToTriggerMs": 5120, "hysteresisDb": 3, "pingPongWindowS": 1}
    assert reply["associationVersion"] == 3
    assert reply["prefixCount"] == 78
    assert len(reply["shared"]) == 17
    verify_control_clocks(parent, child, reply)
    for row in reply["shared"]:
        i, j = row["parentIndex"], row["localIndex"]
        assert row["timeS"] == parent["timeSeconds"][i]
        assert abs(row["timeS"] - reply["startTimeS"] - child["timeSeconds"][j]) < 1e-9
        assert math.dist(parent["rxPositions"][i][0], child["rxPositions"][j][0]) <= 1e-6
    full, local = (reply[key]["events"][0] for key in ("full", "local"))
    assert (full["stepIndex"], local["stepIndex"]) == (87, 41)
    for case, n, event in (("sparseHistory", 19, full), ("sparseReset", 19, full),
                           ("denseHistory", 85, local), ("local", 85, local)):
        assert reply[case]["count"] == n and reply[case]["firstTxId"] == "tx_urban"
        only, = reply[case]["events"]
        assert abs(only["timeS"] - event["timeS"]) < 1e-9
        assert only["previousMs"] < 5120 <= only["elapsedMs"]
    result = page.locator("#a3-window-result")
    expect(result).to_be_visible()
    expect(result).to_contain_text("59.882–71.882 s")
    for selector, score, rate in (("#window-parent-score", "12/17", "70.6%"),
                                  ("#window-local-score", "13/17", "76.5%")):
        expect(page.locator(selector)).to_contain_text(score)
        expect(page.locator(selector)).to_contain_text(rate)
    for label in ("16/17", "95/100", "65/85", "提前 864.035 ms", "78", "稀疏", "加密"):
        expect(result).to_contain_text(label)
    expect(page.locator("#window-switches")).to_contain_text("#88")
    expect(page.locator("#window-switches")).to_contain_text("#42")
    expect(page.locator("#window-switches")).to_contain_text("全程 #88 对应局部 #48")
    expect(page.locator("#window-switches")).to_contain_text("新增样点 #42")
    expect(page.locator("#trajectory-map-legend")).to_contain_text("最强 AP 达标 85")
    expect(page.locator("#trajectory-map-legend")).to_contain_text("原 A3 切换")
    expect(page.locator("#window-controls")).to_contain_text("19")
    expect(page.locator("#window-controls")).to_contain_text("85")
    expect(page.locator("#window-verdict")).to_contain_text("初始化")
    result.scroll_into_view_if_needed()
    page.screenshot(path=output / "paired.png")
    page.locator("#window-timing summary").click()
    for value in ("864.035", "−288.002", "576.033", "60.842", "60.554", "640.093", "64.060",
                  "未舍入", "720.029", "144.006"):
        expect(page.locator("#window-timing")).to_contain_text(value)
    page.locator("#window-timing").scroll_into_view_if_needed()
    page.screenshot(path=output / "timers.png")
    page.locator("#window-timing summary").click()
    page.locator("#window-local-event").click()
    expect(page.locator("#input-csi-time")).to_have_value("41")
    page.locator("#window-local-anchor").click()
    expect(page.locator("#input-csi-time")).to_have_value("47")
    page.locator("#window-pairs summary").click()
    expect(page.locator("#window-pairs tbody tr")).to_have_count(17)
    page.locator("#window-pairs [data-local-index='42']").click()
    expect(page.locator("#input-csi-time")).to_have_value("42")
    expect(page.locator("#select-csi-tx")).to_have_value("tx_lobby")
    # Threshold changes must re-score cached measurements without another request.
    extra = []
    page.route(endpoint, lambda route: (extra.append(route.request.url), route.abort()))
    page.locator("#trajectory-threshold").fill("-1")
    for selector in ("#window-parent-score", "#window-local-score"):
        expect(page.locator(selector)).to_contain_text("0/17")
    page.locator("#trajectory-threshold").fill("-90")
    expect(page.locator("#window-local-score")).to_contain_text("13/17")
    assert not extra
    page.unroute(endpoint)
    for broken in ({**reply, "associationVersion": 2}, {**reply, "parentRunId": "unrelated"}, {**reply, "shared": reply["shared"][:-1]},
                   {**reply, "policy": {**reply["policy"], "hysteresisDb": 10}}):
        button.click()
        page.route(endpoint, lambda route: route.fulfill(json=broken), times=1)
        button.click()
        expect(page.locator("#a3-window [role=alert]")).to_contain_text("对齐")
        expect(result).to_have_count(0)
    page.locator("#btn-retry-a3-window").click()
    expect(result).to_be_visible()
    page.locator("#window-pairs summary").click()
    for lang, width in (("en", 1024), ("en", 390), ("zh", 390)):
        page.locator("[data-studio-language]").select_option(lang)
        page.set_viewport_size({"width": width, "height": 850})
        for selector in ("#a3-window", "#window-controls", "#window-pairs", "#trajectory-diagnostics"):
            assert page.locator(selector).evaluate("el => el.scrollWidth <= el.clientWidth + 1"), (selector, width, lang)
        page.locator("#window-controls").scroll_into_view_if_needed()
        page.screenshot(path=output / f"paired-{lang}-{width}.png")
    page.set_viewport_size({"width": 1440, "height": 960})
    page.locator("#window-pairs summary").click()
    # A delayed comparison must never overwrite a changed local trial.
    button.click()
    delayed = []
    page.route(endpoint, lambda route: delayed.append(route))
    with page.expect_request(endpoint):
        button.click()
    expect(page.locator("#a3-window [role=status]")).to_be_visible()
    page.unroute(endpoint)
    with page.expect_response(endpoint) as refreshed:
        page.locator("#trial-ttt").fill("640")
    assert refreshed.value.json()["policy"]["timeToTriggerMs"] == 640
    delayed.pop().fulfill(json=reply)
    expect(result).to_contain_text("TTT 640 ms")
    expect(result).not_to_contain_text("提前 864.035 ms")
    page.locator("#trial-ttt").fill("0")
    expect(result).to_contain_text("TTT 0 ms")
    expect(page.locator("#window-timing")).to_have_count(0)
    expect(result).to_contain_text("首次满足条件")
    page.locator("#trial-ttt").fill("640")
    expect(result).to_contain_text("TTT 640 ms")
    button.click()
    print("PASS paired A3 · 12 vs 13/17 · 16/17 AP · 2x2 controls · signed delta and timing · retry and stale response", flush=True)


def verify_initialization(page, child_id):
    page.locator("#select-csi-history").select_option(child_id)
    expect(page.locator("#trajectory-refined-result")).to_contain_text("63.002")
    page.locator("#btn-use-parent-trial").click()
    expect(page.locator("#trial-ttt")).to_have_value("5120")
    expect(page.locator("#trial-events")).to_contain_text("No handover")
    with page.expect_response("**/handover-window") as response:
        page.locator("#btn-compare-a3-window").click()
    data = response.value.json()
    assert data["denseHistory"]["firstTxId"] == "tx_urban"
    assert data["local"]["firstTxId"] == "tx_lobby"
    assert len(data["denseHistory"]["events"]) == 1 and not data["local"]["events"]
    print("63.002 s sensitivity", {case: [round(e["timeS"], 6) for e in data[case]["events"]]
                                   for case in ("full", "sparseHistory", "sparseReset", "denseHistory", "local")}, flush=True)
    expect(page.locator("#window-controls")).to_contain_text("No switch")
    expect(page.locator("#window-verdict")).to_contain_text("Lobby AP")
    expect(page.locator("#window-time-delta")).to_have_count(0)
    page.locator("#btn-return-current-csi").click()
    expect(page.locator("#input-csi-time")).to_have_value("86")
    print("PASS 63.002s · with prehistory one switch, reset starts on Lobby · no fabricated delta", flush=True)
