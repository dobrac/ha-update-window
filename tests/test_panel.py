"""Run the browser test with Playwright and PANEL_CHROMIUM set to a Chromium binary."""
import os
import unittest
from html.parser import HTMLParser
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

import test_update as fixtures
from update_window import updater as app


class PanelIds(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []

    def handle_starttag(self, tag, attrs):
        if element_id := dict(attrs).get("id"):
            self.ids.append(element_id)


class TestPanel(unittest.TestCase):
    def test_unique_element_ids(self):
        parser = PanelIds()
        parser.feed(Path("update_window/panel.html").read_text())
        self.assertTrue(parser.ids)
        self.assertCountEqual(parser.ids, set(parser.ids))

    @unittest.skipUnless(os.environ.get("PANEL_CHROMIUM"), "Optional Chromium interaction test")
    def test_visible_start_button_submits_reviewed_queue(self):
        from playwright.sync_api import expect, sync_playwright

        case = fixtures.TestWindow()
        self.addCleanup(case.doCleanups)
        case.setUp()
        panel = case.panel()
        case.opts.update(core_policy="disabled", system_entities=[fixtures.APP])
        self.enterContext(patch.object(app, "marketplace", return_value=True))
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), app.Handler))
        server.panel = panel
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ["PANEL_CHROMIUM"])
            page = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True)
            page.goto(f"http://127.0.0.1:{server.server_port}/")
            page.get_by_text("Release dates and delay deadlines").tap()
            expect(page.locator("#dates li")).to_have_count(2)
            expect(page.locator("#dates li").first).to_contain_text("Release time unavailable")
            page.get_by_role("checkbox", name="Skip the 48-hour delay for this run only").check()
            run = page.get_by_role("button", name="Run now", exact=True)
            dialog = page.get_by_role("dialog")
            run.tap()
            expect(dialog).to_contain_text("Install 2 reviewed updates")
            dialog.get_by_role("button", name="Cancel").tap()
            self.assertTrue(panel.commands.empty())
            run.tap()
            dialog.get_by_role("button", name="Start updates", exact=True).tap()
            expect(dialog).to_be_hidden(timeout=2000)
            expect(page.locator("#live")).to_be_visible()
            command = panel.commands.get(timeout=2)
            self.assertTrue(command["skip"])
            self.assertEqual([row[0] for row in command["targets"]], [fixtures.HACS, fixtures.APP])
            self.assertTrue(panel.commands.empty())
            case.req.assert_not_called()

            # All Home Assistant calls are mocked by TestWindow.
            app.tick(case.opts, case.journal, command=command)
            case.states[fixtures.HACS]["attributes"].update(in_progress=True, update_percentage=42)
            expect(page.get_by_text("42%", exact=True)).to_be_visible(timeout=8000)
            expect(page.get_by_text("0 of 2 confirmed")).to_be_visible()
            browser.close()
