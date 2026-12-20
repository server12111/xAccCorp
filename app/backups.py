# -*- coding: utf-8 -*-
"""Бэкапы базы данных.

По расписанию (BACKUP_HOURS, по умолчанию 2 раза в сутки) бот:
  1. Делает безопасную копию shop.db через SQLite backup API
     (можно прямо при живой записи — копия всегда консистентна).
  2. Складывает её в DATA_DIR/backups (хранятся последние BACKUP_KEEP штук).
  3. Сообщает в лог-группу о результате без самого файла.
"""
import asyncio
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path

from aiogram import Bot

from . import config, db, logs

log = logging.getLogger("xcorp.backups")


def parse_hours() -> list:
    """Часы бэкапа из BACKUP_HOURS (например '6,18'). Пусто/мусор -> [6, 18]."""
    hours = []
    for part in str(config.BACKUP_HOURS).replace(";", ",").split(","):
        part = part.strip()
        if part.isascii() and part.isdigit() and len(part) <= 2:
            h = int(part)
            if 0 <= h <= 23 and h not in hours:
                hours.append(h)
    return sorted(hours) or [6, 18]


async def make_backup() -> Path:
    """Локальная копия БД + ротация старых копий. Возвращает путь к свежей."""
    backup_dir = Path(config.DATA_DIR) / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    dest = backup_dir / f"shop-{datetime.now().strftime('%Y-%m-%d_%H-%M-%S_%f')}.db"
    # Незаконченная копия не должна вытеснить рабочую при ротации.
    temp = dest.with_suffix(".partial")
    try:
        await db.backup_to(str(temp))
        temp.replace(dest)
    finally:
        temp.unlink(missing_ok=True)

    keep = max(1, int(config.BACKUP_KEEP))
    files = sorted(p for p in backup_dir.glob("shop-*.db") if p != dest and
                   re.fullmatch(r"shop-\d{4}-\d\d-\d\d_\d\d-\d\d(?:-\d\d_\d{6})?\.db", p.name))
    for old in files[:max(0, len(files) - keep + 1)]:
        try:
            old.unlink()
        except OSError:
            pass
    return dest


async def send_backup(bot: Bot) -> bool:
    """База содержит личные данные. В группу уходит только уведомление."""
    path = await make_backup()
    size_kb = path.stat().st_size / 1024
    chat = config.LOG_CHAT_ID
    if not chat or bot is None:
        log.info("Бэкап сохранён локально: %s (%.1f KB), лог-чат выключен", path.name, size_kb)
        return False

    return await logs.notify(
        bot, "BACKUP", f"Копия сохранена на сервере · {size_kb:.1f} КБ."
    )


async def backup_loop(bot: Bot) -> None:
    """Создаёт локальную копию в ближайший час из BACKUP_HOURS."""
    while True:
        now = datetime.now()
        targets = []
        for h in parse_hours():
            t = now.replace(hour=h, minute=0, second=0, microsecond=0)
            if t <= now:
                t += timedelta(days=1)
            targets.append(t)
        target = min(targets)
        log.info("Следующий бэкап БД: %s", target.strftime("%Y-%m-%d %H:%M"))
        await asyncio.sleep(max(1.0, (target - now).total_seconds()))
        try:
            await send_backup(bot)
        except Exception:
            log.exception("backup failed")
