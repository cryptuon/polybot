"""New strategy configs must default to shadow (paper) mode."""

from pathlib import Path

from polybot.db.sqlite_store import SQLiteStore


async def test_new_strategy_config_defaults_to_shadow(tmp_path: Path) -> None:
    store = SQLiteStore(db_path=tmp_path / "state.db")
    await store.connect()
    try:
        await store.save_strategy_config("arbitrage", enabled=True, config={})
        config = await store.get_strategy_config("arbitrage")
        assert config is not None
        assert config["shadow"] is True
    finally:
        await store.close()
