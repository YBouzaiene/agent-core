from pathlib import Path

def pytest_configure(config):
    marker = Path('.pytest_cache/review-check-observed')
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text('ran')
