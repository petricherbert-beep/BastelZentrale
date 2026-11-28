"""Zentrale Konfiguration (lädt .env aus Projekt-Wurzel)."""
from __future__ import annotations

import os
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*a, **k):  # type: ignore
        return False

BASE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BASE_DIR.parent

# .env in Projekt-Wurzel und backend/ laden
for _cand in (PROJECT_DIR / ".env", BASE_DIR / ".env"):
    if _cand.exists():
        load_dotenv(_cand)

SUPABASE_URL = os.getenv("SUPABASE_URL", "").strip()
SUPABASE_PUBLISHABLE_KEY = os.getenv("SUPABASE_PUBLISHABLE_KEY", "").strip()
SUPABASE_SECRET_KEY = os.getenv("SUPABASE_SECRET_KEY", "").strip()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()

# Service-Role-Key (für serverseitige DDL/Imports, umgeht RLS)
SERVICE_KEY = SUPABASE_SECRET_KEY

BUDGET_NETTO = float(os.getenv("BUDGET_NETTO", "1999"))
MWST_SATZ = float(os.getenv("MWST_SATZ", "0.2"))

# Pfad zur Regeldatei (Single Source of Truth)
LIEFERANTEN_JSON = PROJECT_DIR / "backend" / "lieferanten.json"