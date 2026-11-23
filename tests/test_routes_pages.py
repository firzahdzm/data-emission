import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from emission_tracker.config import PersonConfig
from emission_tracker.db import init_schema, sync_team
from emission_tracker.web.routes_pages import register_pages


HK_F1 = "5AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA1"
HK_F2 = "5AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA2"
CK_F1 = "5CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC1"


@pytest.fixture
def app(memory_db: sqlite3.Connection):
    # NOTE: FastAPI TestClient runs on a worker thread → need check_same_thread=False.
    # Use a fresh connection (not the conftest fixture) to allow cross-thread access.
    conn = sqlite3.connect(":memory:", detect_types=sqlite3.PARSE_DECLTYPES, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    init_schema(conn)
    sync_team(
        conn,
        [
            PersonConfig(
                name="Alice",
                hotkeys=[
                    {"hotkey": HK_F1, "coldkey": CK_F1},
                    {"hotkey": HK_F2, "coldkey": CK_F1},
                ],
            )
        ],
        subnet_id=56,
    )
    # Use midnight UTC to avoid future-timestamp issues vs sandbox clock
    conn.execute(
        "INSERT INTO snapshots (id, taken_at, status) VALUES (1, ?, 'ok')",
        (datetime(2026, 5, 17, 0, 0, tzinfo=timezone.utc),),
    )
    # Emission stored in RAO (10^9 = 1 alpha). 1.0 α + 0.5 α = 1.5 α total.
    conn.execute("INSERT INTO neuron_snapshots VALUES (1, ?, 10, 1_000_000_000, 1)", (HK_F1,))
    conn.execute("INSERT INTO neuron_snapshots VALUES (1, ?, 11, 500_000_000, 1)", (HK_F2,))
    conn.commit()
    a = FastAPI()
    a.state.db_conn = conn
    register_pages(a)
    yield a
    conn.close()


def test_dashboard_renders_with_person_row(app):
    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "Alice" in resp.text
    # 1.5 alpha (= 1.5 × 10^9 RAO seeded) should be displayed as "1.5000 α"
    assert "1.5000 α" in resp.text


def test_dashboard_per_hotkey_rows_and_status(app):
    """New dashboard renders one row per hotkey with truncated address + status."""
    client = TestClient(app)
    resp = client.get("/")
    # Per-hotkey amounts
    assert "1.0000 α" in resp.text  # HK_F1 row
    assert "0.5000 α" in resp.text  # HK_F2 row
    # Both rows currently registered
    assert "registered" in resp.text
    # Hotkey address shown truncated (first 8 chars must appear)
    assert HK_F1[:8] in resp.text
    assert HK_F2[:8] in resp.text


def test_captures_page_renders(app):
    client = TestClient(app)
    resp = client.get("/captures")
    assert resp.status_code == 200
    # Page header (CSS upper-cases this, but raw HTML keeps casing as-is)
    assert "Emission captures" in resp.text
    # Both hotkeys appear as truncated codes
    assert HK_F1[:8] in resp.text
    assert HK_F2[:8] in resp.text
    # Per-snapshot emission cells appear (1.0 α and 0.5 α from seed)
    assert "1.0000 α" in resp.text
    assert "0.5000 α" in resp.text


def test_captures_page_limit_param(app):
    client = TestClient(app)
    resp = client.get("/captures?limit=5")
    assert resp.status_code == 200
    # The numeric input echoes the limit
    assert 'value="5"' in resp.text


def test_archive_page_empty(app):
    client = TestClient(app)
    resp = client.get("/archive")
    assert resp.status_code == 200
    assert "No settlements yet" in resp.text


def test_archive_page_shows_settlement(app):
    from emission_tracker.web.queries import create_settlement
    create_settlement(app.state.db_conn, token_price_usd=1.0, note="Week 1")
    client = TestClient(app)
    resp = client.get("/archive")
    assert resp.status_code == 200
    assert "Week 1" in resp.text


def test_archive_detail_404_for_unknown(app):
    client = TestClient(app)
    resp = client.get("/archive/9999")
    assert resp.status_code == 404


def test_archive_detail_renders_lines(app):
    from emission_tracker.web.queries import create_settlement
    settle = create_settlement(app.state.db_conn, token_price_usd=1.0, note="Test")
    client = TestClient(app)
    resp = client.get(f"/archive/{settle['id']}")
    assert resp.status_code == 200
    # Hotkey codes appear (truncated)
    assert HK_F1[:8] in resp.text
    assert HK_F2[:8] in resp.text
    # Note shown
    assert "Test" in resp.text


def test_dashboard_close_button_hidden_for_non_admin(app):
    # No admin_users configured on this app → never admin
    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "close-period-btn" not in resp.text


def test_dashboard_close_button_visible_for_admin(app):
    from types import SimpleNamespace
    app.state.config = SimpleNamespace(admin_users=["alice"])
    client = TestClient(app)
    resp = client.get("/", headers={"X-Remote-User": "alice"})
    assert resp.status_code == 200
    assert "close-period-btn" in resp.text


def test_kas_page_renders_with_salary_section(app):
    client = TestClient(app)
    resp = client.get("/kas")
    assert resp.status_code == 200
    assert "Total salary paid" in resp.text
    assert "Salary history" in resp.text
    assert "No salary payments yet." in resp.text


def test_format_dt_seconds_helper():
    from datetime import datetime, timezone

    from emission_tracker.web.routes_pages import _format_dt_seconds

    # UTC 14:23:45 → WIB 21:23:45
    dt = datetime(2026, 5, 17, 14, 23, 45, 567890, tzinfo=timezone.utc)
    assert _format_dt_seconds(dt) == "2026-05-17 21:23:45 WIB"

    # SQLite-style ISO string with microseconds + tz → convert + trim
    assert (
        _format_dt_seconds("2026-05-17 18:43:02.250567+00:00")
        == "2026-05-18 01:43:02 WIB"
    )
    # ISO without microseconds → convert
    assert _format_dt_seconds("2026-05-17 18:43:02+00:00") == "2026-05-18 01:43:02 WIB"
    # Naive datetime → assumed UTC
    naive = datetime(2026, 5, 17, 18, 0, 0)
    assert _format_dt_seconds(naive) == "2026-05-18 01:00:00 WIB"
    # None / empty → empty string
    assert _format_dt_seconds(None) == ""
    assert _format_dt_seconds("") == ""


class TestDashboardAdminScripts:
    """Jinja discards anything a child template puts outside its block, so a
    <script> appended past {% endblock %} vanishes silently: the button still
    renders, but nothing is ever wired to it. These tests pin the handler to
    the response body, where a missing block is visible."""

    def _html(self, app, monkeypatch, user: str | None) -> str:
        from types import SimpleNamespace

        monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
        app.state.config = SimpleNamespace(
            admin_users=["alice"],
            tournament=SimpleNamespace(
                address="5Ef5",
                fees_tao={"text": 0.7, "image": 0.4, "env": 0.6},
            ),
        )
        headers = {"X-Remote-User": user} if user else {}
        r = TestClient(app).get("/", headers=headers)
        assert r.status_code == 200
        return r.text

    def test_admin_gets_the_refresh_button_and_its_handler(self, app, monkeypatch):
        html = self._html(app, monkeypatch, "alice")
        assert 'id="balance-refresh-btn"' in html
        # The button is inert without these three.
        assert "/api/balances/refresh" in html
        assert "/api/balances/status" in html
        assert "addEventListener('click'" in html

    def test_every_script_block_survives_the_template_block(self, app, monkeypatch):
        """Guards the whole file, not just this one handler: no <script> may
        be stranded outside {% block content %}."""
        from pathlib import Path

        import emission_tracker.web.routes_pages as rp

        template = (
            Path(rp.__file__).parent / "templates" / "dashboard.html"
        ).read_text()
        endblock = template.index("{% endblock %}")
        assert "<script>" not in template[endblock:], (
            "a <script> sits after {% endblock %} and will never render"
        )

    def test_non_admin_gets_neither_button_nor_handler(self, app, monkeypatch):
        html = self._html(app, monkeypatch, "mallory")
        assert 'id="balance-refresh-btn"' not in html
        assert "/api/balances/refresh" not in html

    def test_admin_sees_the_tournament_controls_and_their_handler(
        self, app, monkeypatch
    ):
        html = self._html(app, monkeypatch, "alice")
        assert 'class="tournament-type"' in html
        assert "/api/tournament/pay/" in html
        assert "/api/stake/unstake-all/" in html
        # Irreversible and slippage-bearing: must not be a bare click.
        assert "confirm" in html.lower()

    def test_non_admin_sees_no_money_controls(self, app, monkeypatch):
        html = self._html(app, monkeypatch, "mallory")
        assert 'class="tournament-type"' not in html
        assert "/api/tournament/pay/" not in html
        assert "/api/stake/unstake-all/" not in html


def test_a_tournament_without_a_fee_shows_as_closed(app, monkeypatch):
    """A closed tournament stays on the card, greyed out, so its absence
    reads as "closed" rather than as something missing. It must not be
    tickable: the API and the signer would both refuse it."""
    from types import SimpleNamespace

    monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
    app.state.config = SimpleNamespace(
        admin_users=["alice"],
        tournament=SimpleNamespace(
            address="5Ef5", fees_tao={"text": 0.7, "image": 0.4}
        ),
    )
    html = TestClient(app).get("/", headers={"X-Remote-User": "alice"}).text

    assert 'value="text"' in html
    assert 'value="image"' in html
    assert 'value="env"' not in html
    assert 'class="tournament-type is-closed"' in html
    # quant has no fee in this config either, so it is closed too; look
    # at env's own label.
    closed = html[html.index('title="Turnamen env sudah ditutup"'):]
    closed = closed[:closed.index("</label>")]
    assert "env" in closed and "ditutup" in closed
    assert "disabled" in closed


def test_quant_is_on_the_card_with_its_fee(app, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
    app.state.config = SimpleNamespace(
        admin_users=["alice"],
        tournament=SimpleNamespace(
            address="5Ef5",
            fees_tao={"text": 0.7, "image": 0.4, "quant": 0.6},
        ),
    )
    html = TestClient(app).get("/", headers={"X-Remote-User": "alice"}).text

    assert 'value="quant"' in html
    box = html[html.index('value="quant"'):]
    box = box[:box.index("</label>")]
    assert "0.6 τ" in box
    # Open tournaments first; the closed env sits at the end.
    assert html.index('value="image"') < html.index('value="quant"')
    assert html.index('value="quant"') < html.index('class="tournament-type is-closed"')


def test_the_action_log_starts_collapsed(app, monkeypatch):
    """A log panel that renders open eats a third of the dashboard on
    every page load; it is worth a glance after a click, not standing
    room. Collapsed unless the operator opened it last time."""
    from types import SimpleNamespace

    monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
    app.state.config = SimpleNamespace(
        admin_users=["alice"],
        tournament=SimpleNamespace(
            address="5Ef5", fees_tao={"text": 0.7, "image": 0.4, "env": 0.6}
        ),
    )
    html = TestClient(app).get("/", headers={"X-Remote-User": "alice"}).text

    start = html.index('id="actions-panel"')
    tag = html[html.rindex("<", 0, start):html.index(">", start)]
    assert tag.startswith("<details")
    assert " open" not in tag
    assert "loadActions" in html


class TestBalancesShowTheirAge:
    """A card showing "Stake 0.71 τ" sat next to btcli reporting nothing
    to unstake. Both were right: the chain had changed and the card was
    most of a day old. Without the age, the stale figure reads as the
    chain's answer."""

    def test_the_card_says_how_old_its_figures_are(self, app, monkeypatch):
        from types import SimpleNamespace

        monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
        app.state.config = SimpleNamespace(admin_users=["alice"], subnet_id=56)
        html = TestClient(app).get("/", headers={"X-Remote-User": "alice"}).text
        assert "coldkey-age" in html

    def test_a_money_action_re_reads_the_wallet_before_reloading(
        self, app, monkeypatch
    ):
        """Reloading alone re-renders the same stored balances, so the
        operator would see pre-transaction figures after a payment.
        The queue reloads once, when it drains."""
        from types import SimpleNamespace

        monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
        app.state.config = SimpleNamespace(
            admin_users=["alice"],
            subnet_id=56,
            tournament=SimpleNamespace(
                address="5Ef5", fees_tao={"text": 0.7}
            ),
        )
        html = TestClient(app).get("/", headers={"X-Remote-User": "alice"}).text
        assert "location.reload();" in html
        assert "if (jobQueue.length) { drain(); return; }" in html


@pytest.mark.parametrize(
    "delta,expected",
    [
        (timedelta(seconds=30), "baru saja"),
        (timedelta(minutes=20), "20 menit lalu"),
        (timedelta(hours=14), "14 jam lalu"),
        (timedelta(days=3), "3 hari lalu"),
    ],
)
def test_age_reads_as_a_person_would_say_it(delta, expected):
    from emission_tracker.web.routes_pages import _format_age

    now = datetime(2026, 9, 13, 12, 0, tzinfo=timezone.utc)
    assert _format_age(now - delta, now=now) == expected


def test_age_of_a_wallet_never_read_says_so():
    from emission_tracker.web.routes_pages import _format_age

    assert _format_age(None) == "belum pernah"


class TestBulkUnstake:
    """One button, several wallets, real money. What the page must not
    do is as important as what it does."""

    def _html(self, app, monkeypatch, user="alice"):
        from types import SimpleNamespace

        monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
        app.state.config = SimpleNamespace(
            admin_users=["alice"],
            subnet_id=56,
            treasury_coldkey="",
            tournament=SimpleNamespace(
                address="5Ef5", fees_tao={"text": 0.7, "image": 0.4}
            ),
        )
        headers = {"X-Remote-User": user} if user else {}
        return TestClient(app).get("/", headers=headers).text

    def test_admin_gets_the_button(self, app, monkeypatch):
        assert 'id="bulk-unstake-btn"' in self._html(app, monkeypatch)

    def test_the_wallets_are_chosen_inside_the_dialog(self, app, monkeypatch):
        """Not with checkboxes scattered across the grid: it is one
        decision, and it reads better as one list than as fifteen ticks
        the operator has to scroll past to count."""
        html = self._html(app, monkeypatch)
        assert "snPick(" in html
        assert 'class="coldkey-select"' not in html

    def test_it_asks_for_the_typed_word_and_an_unlock_value(
        self, app, monkeypatch
    ):
        html = self._html(app, monkeypatch)
        bulk = html[html.index("--- bulk unstake"):]
        assert "required: 'unstake'" in bulk
        assert "secretLabel" in bulk

    def test_cancelling_the_picker_sends_nothing(self, app, monkeypatch):
        """Escape and Cancel both resolve falsy."""
        bulk = self._html(app, monkeypatch)
        assert "!picked || !picked.ok) return" in bulk

    def test_an_empty_selection_says_so_instead_of_closing_quietly(
        self, app, monkeypatch
    ):
        """Closing in silence is indistinguishable from a dead button —
        an evening went into establishing that a click which appeared to
        do nothing had in fact sent nothing."""
        bulk = self._html(app, monkeypatch)
        assert "Belum ada wallet yang dicentang." in bulk

    def test_a_script_error_surfaces_instead_of_vanishing(
        self, app, monkeypatch
    ):
        """An exception mid-flow ended the click with no request, no
        message, and nothing in a console the operator would think to
        open."""
        bulk = self._html(app, monkeypatch)
        assert "Gagal di sisi halaman" in bulk
        assert "Tidak ada transaksi yang dikirim" in bulk

    def test_a_failure_does_not_stop_the_remaining_wallets(
        self, app, monkeypatch
    ):
        """Continuing is the whole point of running them separately:
        the queue records the outcome and moves on."""
        html = self._html(app, monkeypatch)
        drain = html[html.index("async function drain()"):]
        assert "tally.failures.push" in drain
        assert "break" not in drain[:drain.index("} finally")]

    def test_an_unknown_outcome_is_not_counted_as_a_failure(
        self, app, monkeypatch
    ):
        """409 from this endpoint means the money may have moved; called
        a failure, it invites the retry that unstakes twice."""
        bulk = self._html(app, monkeypatch)
        assert "r.status === 409 ? 'unknown' : 'failed'" in bulk

    def test_non_admin_gets_none_of_it(self, app, monkeypatch):
        html = self._html(app, monkeypatch, user="mallory")
        assert 'id="bulk-unstake-btn"' not in html
        assert "snPick(" not in html


class TestTreasuryButtons:
    """Two buttons that move real money between the team's wallets."""

    PARENT = "5HERhLCKSpmTiRD6EpnsY7DUnVqUThaANhYgXYAWqZZ28fLB"

    def _html(self, app, monkeypatch, user="alice", treasury=None):
        from types import SimpleNamespace

        monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
        app.state.config = SimpleNamespace(
            admin_users=["alice"],
            subnet_id=56,
            treasury_coldkey=self.PARENT if treasury is None else treasury,
            tournament=SimpleNamespace(address="5Ef5", fees_tao={"text": 0.7}),
        )
        headers = {"X-Remote-User": user} if user else {}
        return TestClient(app).get("/", headers=headers).text

    def test_admin_gets_both_buttons(self, app, monkeypatch):
        html = self._html(app, monkeypatch)
        assert 'id="sweep-btn"' in html
        assert 'id="distribute-btn"' in html

    def test_they_are_hidden_until_a_treasury_is_configured(
        self, app, monkeypatch
    ):
        """Rendering a button that can only 503 teaches people to ignore
        errors."""
        html = self._html(app, monkeypatch, treasury="")
        assert 'id="sweep-btn"' not in html
        assert 'id="distribute-btn"' not in html

    def test_non_admin_gets_neither(self, app, monkeypatch):
        html = self._html(app, monkeypatch, user="mallory")
        assert 'id="sweep-btn"' not in html
        assert 'id="distribute-btn"' not in html

    def test_balances_come_from_the_chain_not_the_cards(self, app, monkeypatch):
        """The cards are a once-a-day TaoStats read and have already been
        wrong about a wallet this week."""
        html = self._html(app, monkeypatch)
        assert "/api/treasury/balances" in html

    def test_both_dialogs_demand_a_typed_word(self, app, monkeypatch):
        html = self._html(app, monkeypatch)
        treasury = html[html.index("--- treasury: sweep in"):]
        assert "required: 'pooling'" in treasury
        assert "required: 'distribute'" in treasury

    def test_a_wallet_whose_balance_is_unreadable_is_never_swept(
        self, app, monkeypatch
    ):
        """null means "we could not read it". Treated as a number it
        would become a nonsense amount."""
        html = self._html(app, monkeypatch)
        treasury = html[html.index("--- treasury: sweep in"):]
        assert "rao === null) continue" in treasury

    def test_the_treasury_is_never_swept_into_itself(self, app, monkeypatch):
        html = self._html(app, monkeypatch)
        treasury = html[html.index("--- treasury: sweep in"):]
        assert "coldkey === TREASURY" in treasury

    def test_an_unknown_outcome_is_counted_apart_from_a_failure(
        self, app, monkeypatch
    ):
        html = self._html(app, monkeypatch)
        assert "r.status === 409 ? 'unknown' : 'failed'" in html


def test_the_action_log_header_has_one_caret_and_is_not_a_link(app, monkeypatch):
    """pico styles every <summary> with its own chevron and accordion
    colour, so the heading rendered with two carets and in link blue."""
    from pathlib import Path

    import emission_tracker.web.routes_pages as rp

    css = (Path(rp.__file__).parent / "static" / "style.css").read_text()
    assert ".panel-compact > summary::after { display: none; }" in css
    assert "details.panel > summary:not([role])" in css


class TestEveryPageKnowsWhoIsLookingAtIt:
    """The header renders the signed-in name and the Keluar button from
    the same two values. They were passed by hand per handler, so
    Emissions and Snapshots rendered a header missing both — and the
    next page added would have missed them too."""

    PAGES = ["/", "/captures", "/history", "/archive", "/kas"]

    def _client(self, app, monkeypatch):
        from types import SimpleNamespace

        monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
        app.state.config = SimpleNamespace(
            admin_users=["alice"], subnet_id=56, treasury_coldkey="",
            tournament=None,
        )
        return TestClient(app)

    @pytest.mark.parametrize("path", PAGES)
    def test_the_header_names_the_user_and_offers_a_way_out(
        self, app, monkeypatch, path
    ):
        r = self._client(app, monkeypatch).get(
            path, headers={"X-Remote-User": "alice"}
        )
        assert r.status_code == 200
        assert 'action="/logout"' in r.text
        assert "Keluar" in r.text

    @pytest.mark.parametrize("path", PAGES)
    def test_no_logout_button_when_nobody_is_signed_in(
        self, app, monkeypatch, path
    ):
        """Behind Basic Auth or on a dev box there is no session to end,
        and a button that cannot work is worse than no button."""
        r = self._client(app, monkeypatch).get(path)
        assert r.status_code == 200
        assert 'action="/logout"' not in r.text


def test_the_dialog_rows_outrank_picos_form_styling():
    """pico styles form fields through a chain of :not() selectors that
    outranks a plain `.sn-row input`, so the amount fields rendered at
    full form height — five wallets filled the dialog and the other ten
    were a scroll away. The overrides have to be id-prefixed to win."""
    from pathlib import Path

    import emission_tracker.web.routes_pages as rp

    css = (Path(rp.__file__).parent / "static" / "style.css").read_text()
    assert '#sn-modal .sn-row input[type="number"]' in css
    assert '#sn-modal .sn-row-check input[type="checkbox"]' in css


class TestNothingReloadsOverAnOpenDialog:
    """A page that reloads itself while someone is filling in a dialog
    wipes the wallets they ticked and the value they typed. From their
    side that is a click that did nothing — and it is why an unstake
    attempt left no trace on the server at all."""

    def _html(self, app, monkeypatch):
        from types import SimpleNamespace

        monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
        app.state.config = SimpleNamespace(
            admin_users=["alice"], subnet_id=56, treasury_coldkey="",
            tournament=SimpleNamespace(address="5Ef5", fees_tao={"text": 0.7}),
        )
        return TestClient(app).get("/", headers={"X-Remote-User": "alice"}).text

    def test_the_five_minute_refresh_is_not_a_meta_tag(self, app, monkeypatch):
        """<meta http-equiv="refresh"> cannot be told to wait."""
        html = self._html(app, monkeypatch)
        head = html[: html.index("</head>")]
        assert "http-equiv" not in head
        assert "300000" in html

    def test_the_periodic_refresh_yields_to_a_dialog_or_a_batch(
        self, app, monkeypatch
    ):
        html = self._html(app, monkeypatch)
        assert "if (!window.snCanReload()) return;" in html
        assert "window.snCanReload = () => !dlg.open && !window.snBusy;" in html

    def test_the_balance_watcher_yields_too(self, app, monkeypatch):
        """It fires on every service start and takes minutes, so it
        lands mid-run more often than anything else."""
        html = self._html(app, monkeypatch)
        assert "reloadWhenIdle" in html
        assert "!window.snCanReload || !window.snCanReload()" in html

    def test_a_running_batch_marks_the_page_busy(self, app, monkeypatch):
        """The loop that sends the transfers lives in this tab, so a
        reload ends it mid-run: fourteen distributions stopped after
        three, with nothing recorded as failed, because a background
        balance refresh finished and reloaded the page."""
        html = self._html(app, monkeypatch)
        # One queue, so one place marks the page busy — for as long as
        # anything is still waiting in it.
        assert "window.snBusyStart();" in html
        assert "window.snBusyEnd();" in html


def test_a_batch_marks_every_selected_card_before_it_starts(app, monkeypatch):
    """A batch runs one wallet at a time. Cards left blank until their
    turn look like wallets that were never selected — and showing them
    all as "in progress" would be a lie someone could act on, closing
    the tab believing work was in flight that had not been sent."""
    from types import SimpleNamespace

    monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
    app.state.config = SimpleNamespace(
        admin_users=["alice"], subnet_id=56, treasury_coldkey="5HER",
        tournament=SimpleNamespace(address="5Ef5", fees_tao={"text": 0.7}),
    )
    html = TestClient(app).get("/", headers={"X-Remote-User": "alice"}).text

    assert "claimCards(job, 'queued')" in html
    assert "menunggu giliran" in html


def test_a_dialog_that_opens_another_one_is_not_cancelled_by_the_first(
    app, monkeypatch
):
    """The <dialog> close event is queued, not synchronous. Pick wallets
    → confirm means the first dialog's close arrives after the second
    has opened; handled naively it resolved the SECOND dialog with
    "cancelled" and wiped its fields. The confirm button then did
    nothing at all, and no request ever reached the server — three
    rounds of looking for the fault in the wrong place.

    `dlg.open` separates a real close from a superseded one."""
    from types import SimpleNamespace

    monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
    app.state.config = SimpleNamespace(
        admin_users=["alice"], subnet_id=56, treasury_coldkey="5HER",
        tournament=SimpleNamespace(address="5Ef5", fees_tao={"text": 0.7}),
    )
    html = TestClient(app).get("/", headers={"X-Remote-User": "alice"}).text

    assert "if (dlg.open) return;" in html


def test_queued_cards_are_not_repainted_from_yesterdays_history(
    app, monkeypatch
):
    """After each wallet finishes, the page repaints every card from the
    audit table. A wallet still queued has no row of its own yet, so it
    was painted with its newest older row — and the moment the first
    transfer succeeded, every remaining card flashed "berhasil". That
    reads as transfers that never happened, on the one screen that has
    to be trusted about money."""
    from types import SimpleNamespace

    monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
    app.state.config = SimpleNamespace(
        admin_users=["alice"], subnet_id=56, treasury_coldkey="5HER",
        tournament=SimpleNamespace(address="5Ef5", fees_tao={"text": 0.7}),
    )
    html = TestClient(app).get("/", headers={"X-Remote-User": "alice"}).text

    assert "const batchState = new Map();" in html
    assert "if (batchState.has(a.coldkey_ss58)) continue;" in html


class TestCardStripNamesTheRightOperation:
    """The strip said "fee" for anything that was not an unstake, so a
    wallet that had just been swept into the treasury reported a
    tournament fee it never paid — on the one surface people read to
    find out what happened to their money."""

    def _html(self, app, monkeypatch):
        from types import SimpleNamespace

        monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
        app.state.config = SimpleNamespace(
            admin_users=["alice"], subnet_id=56, treasury_coldkey="5HER",
            tournament=SimpleNamespace(address="5Ef5", fees_tao={"text": 0.7}),
        )
        return TestClient(app).get("/", headers={"X-Remote-User": "alice"}).text

    def test_every_operation_has_its_own_word(self, app, monkeypatch):
        html = self._html(app, monkeypatch)
        for op, word in (("pay_tournament", "fee"), ("unstake_all", "unstake"),
                         ("sweep", "pooling"), ("distribute", "distribusi")):
            assert f"{op}: '{word}'" in html

    def test_the_server_and_the_script_use_the_same_words(
        self, app, monkeypatch
    ):
        """The server renders the strip and the script repaints it; a
        mismatch shows one word and then another. The template's map is
        evaluated server-side, so it is checked in the source."""
        from pathlib import Path

        import emission_tracker.web.routes_pages as rp

        template = (Path(rp.__file__).parent / "templates"
                    / "dashboard.html").read_text()
        assert "'sweep': 'pooling'" in template      # rendered by Jinja
        assert "sweep: 'pooling'" in template        # used by the script

    def test_waiting_and_working_look_different(self, app, monkeypatch):
        """They shared a colour, so a run looked like every wallet was
        already in flight — which is exactly what tells someone it is
        safe to close the tab."""
        from pathlib import Path

        import emission_tracker.web.routes_pages as rp

        assert "coldkey-last-queued" in self._html(app, monkeypatch)
        css = (Path(rp.__file__).parent / "static" / "style.css").read_text()
        assert ".coldkey-last-queued" in css


def test_a_distribution_shows_on_the_recipients_card_too(app, monkeypatch):
    """Every distribution is signed by the treasury, so only its card
    moved while eleven wallets waited for money — and the card of the
    person waiting is the first place they look. The recipient writes
    no audit row of its own, so the page paints that card itself."""
    from types import SimpleNamespace

    monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
    app.state.config = SimpleNamespace(
        admin_users=["alice"], subnet_id=56, treasury_coldkey="5HER",
        tournament=SimpleNamespace(address="5Ef5", fees_tao={"text": 0.7}),
    )
    html = TestClient(app).get("/", headers={"X-Remote-User": "alice"}).text

    assert "recipient: ck," in html
    assert "for (const card of [job.cardColdkey, job.recipient])" in html
    assert "paintCardStatus(job.recipient" in html


class TestWorkQueuesInsteadOfLocking:
    """A run used to disable every money button until it finished, so a
    wallet that needed its fee paid waited for someone to notice the
    batch had ended. The signer still answers one request at a time —
    the page queues instead of refusing."""

    def _html(self, app, monkeypatch):
        from types import SimpleNamespace

        monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
        app.state.config = SimpleNamespace(
            admin_users=["alice"], subnet_id=56, treasury_coldkey="5HER",
            tournament=SimpleNamespace(address="5Ef5", fees_tao={"text": 0.7}),
        )
        return TestClient(app).get("/", headers={"X-Remote-User": "alice"}).text

    def test_there_is_no_list_of_buttons_to_disable(self, app, monkeypatch):
        html = self._html(app, monkeypatch)
        assert "moneyButtons" not in html

    def test_every_entry_point_feeds_the_same_queue(self, app, monkeypatch):
        """Four ways to start work, one order of execution — otherwise
        two of them race and the second gets a 409 it did not earn."""
        html = self._html(app, monkeypatch)
        assert "key: `pay:${ck}`" in html
        assert "key: `unstake:${c.coldkey}`" in html
        assert "key: `sweep:${coldkey}`" in html
        assert "key: `distribute:${ck}`" in html

    def test_a_wallet_cannot_be_queued_twice_for_the_same_thing(
        self, app, monkeypatch
    ):
        """The server refuses a second pending action per coldkey, and
        a queue that let one in would spend the wait to earn a 409."""
        html = self._html(app, monkeypatch)
        assert "if (queuedKeys.has(job.key)) continue;" in html
        assert "sudah punya aksi dalam antrean" in html

    def test_the_page_stays_busy_until_the_queue_is_empty(
        self, app, monkeypatch
    ):
        """Anything that reloads mid-queue kills the remaining work:
        eleven distributions were lost that way."""
        html = self._html(app, monkeypatch)
        assert "window.snBusyStart();" in html
        assert "if (jobQueue.length) { drain(); return; }" in html


def test_a_painting_error_cannot_strand_the_queue(app, monkeypatch):
    """Painting a card is cosmetic — the transfer already happened. Left
    unguarded, one bad element reference throws out of the loop and
    leaves the queue half-run with no summary and no reload: a page that
    looks frozen for a reason that has nothing to do with the money."""
    from types import SimpleNamespace

    monkeypatch.delenv("EMISSION_DEV_USER", raising=False)
    app.state.config = SimpleNamespace(
        admin_users=["alice"], subnet_id=56, treasury_coldkey="5HER",
        tournament=SimpleNamespace(address="5Ef5", fees_tao={"text": 0.7}),
    )
    html = TestClient(app).get("/", headers={"X-Remote-User": "alice"}).text

    drain = html[html.index("async function drain()"):]
    assert "console.error('gagal memperbarui tampilan', err)" in drain
    assert "antrean berhenti:" in drain
