# rules/clean-architecture.md

> Файл выключен в ACTIVE_RULES.md по умолчанию.

- [CA-01] Domain не зависит от FastAPI/SQLAlchemy/внешних библиотек — **[+]**
- [CA-02] Application зависит только от Domain — **[+]**
- [CA-03] Infrastructure реализует интерфейсы из Domain/Application — **[+]**
- [CA-04] Роуты (Presentation) — без бизнес-логики, > 10-15 строк — выносить в Application — **[?]**
- [CA-05] Use case не создаёт SQL напрямую, а вызывает репозиторий — **[+]**

---

При нарушении — указать файл/строки, предложить план, не переносить больше
одного файла без подтверждения.
