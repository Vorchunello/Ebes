# EBES — Equity-Based Economy Simulator

> Симулятор экономики без ссудного процента: партнёрство, разделение риска, реальные активы.

## Модули
- **Mudarabah** — инвестор + управляющий, раздел прибыли
- **Musharakah** — совместное партнёрство с долевым участием  
- **Zakat** — перераспределение 2.5% выше нисаба
- **Sukuk** — cash flow от реальных активов
- **Agents** — Mesa-симуляция 1000+ агентов
- **Macro** — ВВП, Джини, торговля (World Bank API)
- **ML** — Prophet forecast, KMeans, Optuna optimizer

## Быстрый старт
```bash
git clone https://github.com/ВАШ_USERNAME/ebes.git
cd ebes
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # заполни API ключи
pytest tests/ -v
uvicorn api.app:app --reload  # API на :8000
python dashboard/app.py       # Дашборд на :8050
```

## Стек
Python 3.11 | pandas | Mesa | Prophet | Optuna | FastAPI | Dash | Plotly | web3.py

## Статус
🚧 В разработке — Этап 1/8
