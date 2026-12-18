import pytest

from fake_http import FakeSession, err, ok, rows
from koc_review.powerbi.client import (
    DaxQueryError, PowerBIAuthError, PowerBIClient, PowerBIError, PowerBINotFoundError,
    PowerBIPermissionError, clean_row,
)

WS = "ws1"
TOKEN = "SECRET-TOKEN-123"
QUERY_PATH = f"/groups/{WS}/datasets/d1/executeQueries"


def make(routes, **kw):
    session = FakeSession(routes)
    sleeps: list[float] = []
    client = PowerBIClient(lambda: TOKEN, session=session, sleep=sleeps.append, **kw)
    return client, session, sleeps


def test_list_reports_sends_bearer_token_and_returns_value():
    client, session, _ = make({("GET", f"/groups/{WS}/reports"): ok({"value": [{"id": "r1", "name": "A"}]})})
    assert client.list_reports(WS) == [{"id": "r1", "name": "A"}]
    assert session.calls[0]["headers"]["Authorization"] == f"Bearer {TOKEN}"


def test_pages_and_datasets():
    client, _, _ = make({
        ("GET", f"/groups/{WS}/reports/r1/pages"): ok({"value": [{"name": "ReportSection1", "displayName": "Overview"}]}),
        ("GET", f"/groups/{WS}/datasets"): ok({"value": [{"id": "d1", "name": "Sales"}]}),
    })
    assert client.report_pages(WS, "r1")[0]["displayName"] == "Overview"
    assert client.list_datasets(WS) == [{"id": "d1", "name": "Sales"}]


def test_execute_query_returns_clean_rows():
    client, session, _ = make({("POST", QUERY_PATH): rows({"[Name]": "Orders", "Table[Expr]": "SUM(x)"})})
    assert client.execute_query(WS, "d1", "EVALUATE INFO.VIEW.MEASURES()") == [{"Name": "Orders", "Expr": "SUM(x)"}]
    assert session.calls[0]["json"]["queries"] == [{"query": "EVALUATE INFO.VIEW.MEASURES()"}]


@pytest.mark.parametrize("method,path", [
    ("POST", f"/groups/{WS}/reports/r1/Clone"),
    ("POST", f"/groups/{WS}/datasets/d1/refreshes"),
    ("DELETE", f"/groups/{WS}/reports/r1"),
    ("PATCH", f"/groups/{WS}/datasets/d1"),
    ("PUT", f"/groups/{WS}/datasets/d1/executeQueries"),
])
def test_read_only_guard_refuses_anything_else_before_sending(method, path):
    client, session, _ = make({})
    with pytest.raises(ValueError, match="read-only"):
        client._request(method, path, "testing")
    assert session.calls == []


def test_401_says_to_log_in_and_never_shows_the_token():
    client, _, _ = make({("GET", f"/groups/{WS}/reports"): err(401, "TokenExpired", "Access token has expired")})
    with pytest.raises(PowerBIAuthError) as e:
        client.list_reports(WS)
    msg = str(e.value)
    assert "401" in msg and "python -m koc_review login" in msg and "TokenExpired" in msg
    assert TOKEN not in msg


def test_403_on_listing():
    client, _, _ = make({("GET", f"/groups/{WS}/reports"): err(403, "Unauthorized", "")})
    with pytest.raises(PowerBIPermissionError, match=r"Access denied \(403\) while listing reports"):
        client.list_reports(WS)


def test_403_on_query_names_the_dataset_and_build_permission():
    client, _, _ = make({("POST", QUERY_PATH): err(403, "PowerBINotAuthorizedException", "")})
    with pytest.raises(PowerBIPermissionError) as e:
        client.execute_query(WS, "d1", "EVALUATE {1}", dataset_name="Sales v2.1")
    assert "No Build permission on dataset 'Sales v2.1'" in str(e.value)
    assert "PowerBINotAuthorizedException" in str(e.value)


def test_404():
    client, _, _ = make({("GET", f"/groups/{WS}/reports/rX/pages"): err(404, "ItemNotFound", "")})
    with pytest.raises(PowerBINotFoundError):
        client.report_pages(WS, "rX")


def test_429_retries_honouring_retry_after_then_succeeds():
    client, session, sleeps = make({("GET", f"/groups/{WS}/reports"): [
        err(429, headers={"Retry-After": "7"}), err(429), ok({"value": []})]})
    assert client.list_reports(WS) == []
    assert sleeps == [7.0, 4.0]          # Retry-After, then backoff 2 * 2**1
    assert len(session.calls) == 3


def test_429_gives_up_after_max_retries():
    client, session, sleeps = make({("GET", f"/groups/{WS}/reports"): err(429)}, max_retries=2)
    with pytest.raises(PowerBIError, match="429"):
        client.list_reports(WS)
    assert len(session.calls) == 3 and sleeps == [2.0, 4.0]


def test_dax_error_400_includes_engine_detail():
    body = {"error": {"code": "DatasetExecuteQueriesError", "pbi.error": {
        "details": [{"code": "DetailsMessage", "detail": {"value": "Function 'INFO.VIEW.MEASURES' does not exist."}}]}}}
    from fake_http import FakeResponse
    client, _, _ = make({("POST", QUERY_PATH): FakeResponse(400, body)})
    with pytest.raises(DaxQueryError, match="INFO.VIEW.MEASURES' does not exist"):
        client.execute_query(WS, "d1", "EVALUATE INFO.VIEW.MEASURES()", dataset_name="Sales")


def test_dax_error_inside_200_result():
    client, _, _ = make({("POST", QUERY_PATH): ok({"results": [{"error": {"message": "Syntax error"}}]})})
    with pytest.raises(DaxQueryError, match="Syntax error"):
        client.execute_query(WS, "d1", "EVALUATE nonsense")


def test_non_json_error_body():
    from fake_http import FakeResponse
    client, _, _ = make({("GET", f"/groups/{WS}/reports"): FakeResponse(500, "<html>Bad gateway</html>")})
    with pytest.raises(PowerBIError, match="500"):
        client.list_reports(WS)


def test_clean_row():
    assert clean_row({"[A]": 1, "T[B]": 2, "Plain": 3}) == {"A": 1, "B": 2, "Plain": 3}
