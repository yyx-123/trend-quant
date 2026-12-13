"""研究路径默认值与环境覆盖。"""

from core.paths import research_db_path, research_market_db_path, research_topics_dir


def test_research_paths_use_independent_data_directory(monkeypatch):
    monkeypatch.delenv("TREND_QUANT_RESEARCH_DB_PATH", raising=False)
    monkeypatch.delenv("TREND_QUANT_RESEARCH_MARKET_DB_PATH", raising=False)
    monkeypatch.delenv("TREND_QUANT_RESEARCH_TOPICS_DIR", raising=False)
    assert research_db_path().name == "trend_quant_research.db"
    assert research_db_path().parent.name == "research"
    assert research_topics_dir().name == "topics"
    assert research_market_db_path().name == "trend_quant.db"
