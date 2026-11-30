import httpx
import pytest
import respx

from emission_tracker.gradients_client import GradientsClient, TournamentBalance

# Verified against the live API on 2026-11-30. api.gradients.io stopped
# serving this path around 2026-11-24 (a bare 404 "Not Found" for every
# coldkey); api.sn56.io answers with the same shape.
BASE_URL = "https://api.sn56.io"
COLDKEY = "5CCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC1"
PATH = f"/tournament/balance/{COLDKEY}"


@respx.mock
def test_reads_the_sn56_api_by_default():
    # Trimmed from a live response, 2026-11-30.
    route = respx.get(f"{BASE_URL}{PATH}").mock(
        return_value=httpx.Response(200, json={
            "coldkey": COLDKEY,
            "balance_rao": 609999999,
            "total_sent_rao": 196559999999,
            "transfer_count": 71,
            "last_transfer_at": "2026-11-30T06:53:12Z",
            "created_at": "2025-10-29T15:01:42.001397Z",
            "updated_at": "2026-11-30T06:58:17.887249Z",
        })
    )
    balance = GradientsClient().get_tournament_balance(COLDKEY)
    assert route.called
    assert balance == TournamentBalance(
        balance_rao=609999999,
        total_sent_rao=196559999999,
        transfer_count=71,
        last_transfer_at="2026-11-30T06:53:12Z",
    )


@respx.mock
def test_a_coldkey_that_never_deposited_has_no_account():
    respx.get(f"{BASE_URL}{PATH}").mock(
        return_value=httpx.Response(404, json={
            "detail": f"Coldkey balance not found for address: {COLDKEY}"
        })
    )
    assert GradientsClient().get_tournament_balance(COLDKEY) is None


@respx.mock
def test_a_missing_route_is_an_error_not_a_missing_account():
    """What api.gradients.io answered once it dropped this path. Read as
    "no account", it made every card claim its wallet never deposited
    for six days; as an error, the card shows a blank instead."""
    respx.get(f"{BASE_URL}{PATH}").mock(
        return_value=httpx.Response(404, json={"detail": "Not Found"})
    )
    with pytest.raises(httpx.HTTPStatusError):
        GradientsClient().get_tournament_balance(COLDKEY)


@respx.mock
def test_a_404_page_from_something_in_between_is_an_error_too():
    respx.get(f"{BASE_URL}{PATH}").mock(
        return_value=httpx.Response(404, text="<html><body>404 Not Found</body></html>")
    )
    with pytest.raises(httpx.HTTPStatusError):
        GradientsClient().get_tournament_balance(COLDKEY)
