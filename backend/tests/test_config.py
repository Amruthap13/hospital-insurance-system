import pytest

from app.core.config import MIN_JWT_SECRET_LENGTH, Settings


def _settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


@pytest.mark.parametrize("secret", ["", "   ", "too-short-secret"])
@pytest.mark.parametrize("environment", ["development", "production"])
def test_missing_or_weak_jwt_secret_is_refused_outside_tests(environment, secret):
    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"):
        _settings(app_env=environment, jwt_secret_key=secret).jwt_signing_key()


def test_configured_jwt_secret_is_used_verbatim():
    secret = "s" * MIN_JWT_SECRET_LENGTH
    assert _settings(app_env="production", jwt_secret_key=secret).jwt_signing_key() == secret


def test_test_environment_gets_a_stable_ephemeral_secret():
    first = _settings(app_env="test", jwt_secret_key="").jwt_signing_key()
    assert len(first) >= MIN_JWT_SECRET_LENGTH
    assert _settings(app_env="test", jwt_secret_key="").jwt_signing_key() == first
