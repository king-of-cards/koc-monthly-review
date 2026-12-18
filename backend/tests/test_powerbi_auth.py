"""Login logic with msal replaced by a fake: no Microsoft endpoints are contacted."""
import pytest

from koc_review.powerbi import auth
from koc_review.settings import PowerBISettings, load_powerbi_settings

SETTINGS = PowerBISettings(tenant_id="tenant", client_id="client", workspace_id="ws")
TOKEN = "SECRET-ACCESS-TOKEN"


class FakeApp:
    accounts: list = []
    silent_result: dict | None = None
    flow: dict = {"user_code": "ABCD", "message": "Go to https://microsoft.com/devicelogin and enter ABCD"}
    device_result: dict = {"access_token": TOKEN, "id_token_claims": {"preferred_username": "bot@koc.in"}}
    instances: list = []

    def __init__(self, client_id, authority, token_cache):
        self.client_id, self.authority, self.cache = client_id, authority, token_cache
        self.device_calls = 0
        FakeApp.instances.append(self)

    def get_accounts(self):
        return self.accounts

    def acquire_token_silent(self, scopes, account):
        assert scopes == auth.SCOPES
        return self.silent_result

    def initiate_device_flow(self, scopes):
        assert scopes == ["https://analysis.windows.net/powerbi/api/.default"]
        return self.flow

    def acquire_token_by_device_flow(self, flow):
        self.device_calls += 1
        return self.device_result


@pytest.fixture
def fake_msal(monkeypatch, tmp_path):
    FakeApp.accounts, FakeApp.silent_result, FakeApp.instances = [], None, []
    FakeApp.device_result = {"access_token": TOKEN, "id_token_claims": {"preferred_username": "bot@koc.in"}}
    monkeypatch.setattr(auth.msal, "PublicClientApplication", FakeApp)
    return tmp_path / ".token_cache.json"


def test_device_code_login_shows_message_and_account(fake_msal):
    shown = []
    result = auth.login(SETTINGS, show=shown.append, cache_path=fake_msal)
    assert shown == ["Go to https://microsoft.com/devicelogin and enter ABCD"]
    assert result.account == "bot@koc.in" and not result.from_cache
    assert FakeApp.instances[0].authority == "https://login.microsoftonline.com/tenant"
    assert TOKEN not in repr(result)


def test_silent_login_first(fake_msal):
    FakeApp.accounts = [{"username": "bot@koc.in"}]
    FakeApp.silent_result = {"access_token": TOKEN}
    shown = []
    result = auth.login(SETTINGS, show=shown.append, cache_path=fake_msal)
    assert result.from_cache and result.account == "bot@koc.in"
    assert shown == [] and FakeApp.instances[0].device_calls == 0


def test_login_failure_shows_error_but_never_token_fields(fake_msal):
    FakeApp.device_result = {"error": "authorization_declined", "error_description": "User declined.\nTrace ID: x",
                             "refresh_token": "SECRET-REFRESH"}
    with pytest.raises(auth.AuthError) as e:
        auth.login(SETTINGS, show=lambda m: None, cache_path=fake_msal)
    assert str(e.value) == "Login failed: authorization_declined - User declined."
    assert "SECRET" not in str(e.value)


def test_device_flow_could_not_start(fake_msal, monkeypatch):
    monkeypatch.setattr(FakeApp, "flow", {"error": "invalid_client", "error_description": "AADSTS7000218: public client flows not enabled"})
    with pytest.raises(auth.AuthError, match="invalid_client - AADSTS7000218"):
        auth.login(SETTINGS, show=lambda m: None, cache_path=fake_msal)


def test_get_token_never_prompts(fake_msal):
    with pytest.raises(auth.AuthError, match="python -m koc_review login"):
        auth.get_token(SETTINGS, cache_path=fake_msal)
    FakeApp.accounts = [{"username": "bot@koc.in"}]
    FakeApp.silent_result = {"access_token": TOKEN}
    assert auth.get_token(SETTINGS, cache_path=fake_msal) == TOKEN
    assert all(a.device_calls == 0 for a in FakeApp.instances)


def test_missing_ids_are_named(fake_msal):
    with pytest.raises(auth.AuthError, match="POWERBI_TENANT_ID, POWERBI_CLIENT_ID"):
        auth.login(PowerBISettings(), cache_path=fake_msal)


def test_service_principal_mode_not_supported_yet(fake_msal):
    with pytest.raises(auth.AuthError, match="POWERBI_AUTH_MODE=user"):
        auth.login(PowerBISettings(auth_mode="service_principal", tenant_id="t", client_id="c"), cache_path=fake_msal)


def test_token_cache_persisted_only_when_changed(tmp_path):
    path = tmp_path / ".token_cache.json"
    cache = auth.load_cache(path)
    auth.save_cache(cache, path)
    assert not path.exists()
    cache.has_state_changed = True
    auth.save_cache(cache, path)
    assert path.exists()
    auth.load_cache(path)  # reads back without error


def test_settings_from_env_file_with_comments(tmp_path, monkeypatch):
    for k in ("POWERBI_AUTH_MODE", "POWERBI_TENANT_ID", "POWERBI_CLIENT_ID", "POWERBI_WORKSPACE_ID"):
        monkeypatch.delenv(k, raising=False)
    env = tmp_path / ".env"
    env.write_text("POWERBI_AUTH_MODE=user            # user | service_principal\n"
                   "POWERBI_TENANT_ID=\nPOWERBI_CLIENT_ID=abc   # app id\n"
                   "POWERBI_WORKSPACE_ID=8968b793-d9b1-4b90-821a-cac75e2bd927\n")
    s = load_powerbi_settings(env)
    assert (s.auth_mode, s.tenant_id, s.client_id) == ("user", "", "abc")
    assert s.workspace_id == "8968b793-d9b1-4b90-821a-cac75e2bd927"
    monkeypatch.setenv("POWERBI_TENANT_ID", "from-env")
    assert load_powerbi_settings(env).tenant_id == "from-env"
