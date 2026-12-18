"""`eng_harness.providers.key_status` is public: whether a key is set, never the key (spec 0009 AC8; lane 22 item 4)."""

from pydantic import SecretStr

from eng_harness.decisions.interfaces import ProviderError, ProviderErrorCode
from eng_harness.providers import key_status


class _Store:
    """A credential store in memory; `broken` makes every read fail as an unavailable store."""

    def __init__(self, keys: dict[str, str], *, broken: bool = False) -> None:
        self._keys, self._broken = keys, broken

    def get(self, key_ref: str) -> SecretStr | None:
        if self._broken:
            raise ProviderError(ProviderErrorCode.CREDENTIAL_STORE)
        value = self._keys.get(key_ref)
        return None if value is None else SecretStr(value)

    def set(self, key_ref: str, secret: SecretStr) -> None:
        self._keys[key_ref] = secret.get_secret_value()

    def delete(self, key_ref: str) -> bool:
        return self._keys.pop(key_ref, None) is not None


def test_key_status_says_whether_a_key_is_set_and_never_returns_it() -> None:
    store = _Store({"decision_key": "placeholder-not-a-secret"})
    assert key_status(store, "decision_key") == "key present"
    assert key_status(store, "llm_key") == "key absent"
    assert key_status(_Store({}, broken=True), "decision_key") == "credential store unavailable"
