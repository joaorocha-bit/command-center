from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from etl import NONE_OPTION, normalize_text, suggest_column
from models import (
    BoardingRecord,
    DashboardState,
    MonthlyRecord,
    default_metas,
    sample_state,
)

DEFAULT_STORAGE_DIR = Path(".cc360_data")
DEFAULT_STORAGE_FILE = DEFAULT_STORAGE_DIR / "persisted_bundle.json"


class StorageError(Exception):
    """Erro controlado ao ler ou gravar estado persistido."""


@dataclass
class PersistedBundle:
    state: DashboardState
    monthly_mapping: Dict[str, str] = field(default_factory=dict)
    boarding_mapping: Dict[str, str] = field(default_factory=dict)
    last_updated: Optional[str] = None
    source_filename: Optional[str] = None


def _to_float_or_none(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def serialize_bundle(bundle: PersistedBundle) -> str:
    """Serializa estado e mapeamentos de colunas para JSON formatado."""
    payload: Dict[str, Any] = {
        "version": 1,
        "last_updated": bundle.last_updated,
        "source_filename": bundle.source_filename,
        "monthly_mapping": dict(bundle.monthly_mapping),
        "boarding_mapping": dict(bundle.boarding_mapping),
        "state": {
            "example": bool(bundle.state.example),
            "metas": {
                k: [v[0], v[1]] for k, v in bundle.state.metas.items()
            },
            "monthly": [asdict(r) for r in bundle.state.monthly],
            "boarding": [asdict(b) for b in bundle.state.boarding],
        },
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def deserialize_bundle(raw_json: str) -> PersistedBundle:
    """Reconstrói PersistedBundle validando estrutura e tipos."""
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise StorageError(f"Arquivo JSON inválido: {exc}") from exc

    if not isinstance(data, dict) or "state" not in data:
        raise StorageError("Estrutura do JSON incompatível com o Command Center 360°.")

    raw_state = data["state"]
    metas = default_metas()
    raw_metas = raw_state.get("metas", {})
    if isinstance(raw_metas, dict):
        for k, pair in raw_metas.items():
            if isinstance(pair, (list, tuple)) and len(pair) == 2:
                metas[str(k)] = (_to_float_or_none(pair[0]), _to_float_or_none(pair[1]))

    monthly: List[MonthlyRecord] = [MonthlyRecord(month_index=i) for i in range(12)]
    for item in raw_state.get("monthly", []):
        if not isinstance(item, dict):
            continue
        idx = int(item.get("month_index", -1))
        if 0 <= idx < 12:
            monthly[idx] = MonthlyRecord(
                month_index=idx,
                tr=_to_float_or_none(item.get("tr")),
                rr=_to_float_or_none(item.get("rr")),
                tt=_to_float_or_none(item.get("tt")),
                tmp=_to_float_or_none(item.get("tmp")),
                giro=_to_float_or_none(item.get("giro")),
                a13=_to_float_or_none(item.get("a13")),
                a1h=_to_float_or_none(item.get("a1h")),
                occ=_to_float_or_none(item.get("occ")),
                sol=_to_float_or_none(item.get("sol")),
                sai=_to_float_or_none(item.get("sai")),
                obs=str(item.get("obs", "") or ""),
            )

    boarding: List[BoardingRecord] = []
    for item in raw_state.get("boarding", []):
        if not isinstance(item, dict) or not item.get("area"):
            continue
        boarding.append(
            BoardingRecord(
                area=str(item["area"]),
                n=_to_float_or_none(item.get("n")),
                med=_to_float_or_none(item.get("med")),
                avg=_to_float_or_none(item.get("avg")),
                p90=_to_float_or_none(item.get("p90")),
                over=_to_float_or_none(item.get("over")),
                sla=_to_float_or_none(item.get("sla")),
                causa=str(item.get("causa", "") or ""),
            )
        )

    state = DashboardState(
        example=bool(raw_state.get("example", False)),
        metas=metas,
        monthly=monthly,
        boarding=boarding,
    )

    m_map = {str(k): str(v) for k, v in data.get("monthly_mapping", {}).items()}
    b_map = {str(k): str(v) for k, v in data.get("boarding_mapping", {}).items()}

    return PersistedBundle(
        state=state,
        monthly_mapping=m_map,
        boarding_mapping=b_map,
        last_updated=data.get("last_updated"),
        source_filename=data.get("source_filename"),
    )


def save_bundle(bundle: PersistedBundle, path: Path = DEFAULT_STORAGE_FILE) -> None:
    """Grava o estado e os mapeamentos de forma atômica em disco."""
    bundle.last_updated = dt.datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = serialize_bundle(bundle)

    fd, tmp_path = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp_cc360_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            tmp_file.write(serialized)
        os.replace(tmp_path, path)
    except Exception as exc:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise StorageError(f"Falha ao salvar dados em disco: {exc}") from exc


def load_bundle(path: Path = DEFAULT_STORAGE_FILE) -> PersistedBundle:
    """Carrega dados persistidos; se não existir ou estiver corrompido, retorna exemplo."""
    if not path.exists():
        return PersistedBundle(state=sample_state())
    try:
        raw = path.read_text(encoding="utf-8")
        return deserialize_bundle(raw)
    except Exception:
        return PersistedBundle(state=sample_state())


def clear_storage(path: Path = DEFAULT_STORAGE_FILE) -> PersistedBundle:
    """Remove o arquivo salvo e restaura o estado inicial de exemplo."""
    if path.exists():
        path.unlink()
    return PersistedBundle(state=sample_state())


def resolve_column_index(
    columns: List[str],
    saved_col: Optional[str],
    hints: Tuple[str, ...],
) -> int:
    """
    Resolve o índice inicial do selectbox ([NONE_OPTION, *columns]):
      1. Se houver coluna salva pelo usuário, prioriza exatamente ela (ou equivalente normalizada).
      2. Caso contrário, usa a sugestão automática por palavras-chave.
    """
    if saved_col is not None:
        if saved_col == NONE_OPTION:
            return 0
        if saved_col in columns:
            return columns.index(saved_col) + 1
        norm_saved = normalize_text(saved_col)
        for idx, col in enumerate(columns):
            if normalize_text(col) == norm_saved:
                return idx + 1
    return suggest_column(columns, hints)