from __future__ import annotations

import io
import re
import unicodedata
from typing import Dict, List, Optional, Tuple

import pandas as pd

from models import BoardingRecord, MONTHS_SHORT, MonthlyRecord

NONE_OPTION = "— Não mapear —"


class DataImportError(Exception):
    """Erro controlado durante leitura ou conversão de planilhas."""


def normalize_text(text: str) -> str:
    nfkd = unicodedata.normalize("NFD", str(text).lower().strip())
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in nfkd if not unicodedata.combining(c)))


def parse_number(value: object) -> Optional[float]:
    if value is None or pd.isna(value):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().replace("%", "").replace(" ", "")
    if s in ("", "-", "—", "nan", "None"):
        return None
    # Trata padrão brasileiro (1.234,56) vs americano (1,234.56)
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def parse_month_index(value: object) -> Optional[int]:
    if value is None or pd.isna(value):
        return None
    if isinstance(value, (int, float)):
        idx = int(value) - 1
        return idx if 0 <= idx < 12 else None
    if hasattr(value, "month"):
        return int(value.month) - 1

    norm = normalize_text(str(value))
    if not norm:
        return None
    if norm.isdigit():
        idx = int(norm) - 1
        return idx if 0 <= idx < 12 else None

    for i, m in enumerate(MONTHS_SHORT):
        if norm.startswith(m.lower()):
            return i
    return None


def list_excel_sheets(file_bytes: bytes, filename: str) -> List[str]:
    if filename.lower().endswith(".csv"):
        return ["CSV"]
    try:
        xl = pd.ExcelFile(io.BytesIO(file_bytes))
        return list(xl.sheet_names)
    except Exception as exc:
        raise DataImportError(f"Não foi possível abrir o arquivo '{filename}': {exc}") from exc


def load_dataframe(file_bytes: bytes, filename: str, sheet_name: str, header_row: int = 0) -> pd.DataFrame:
    try:
        if filename.lower().endswith(".csv"):
            df = pd.read_csv(io.BytesIO(file_bytes), sep=None, engine="python", header=header_row)
        else:
            df = pd.read_excel(io.BytesIO(file_bytes), sheet_name=sheet_name, header=header_row)
    except Exception as exc:
        raise DataImportError(f"Erro ao ler os dados da aba '{sheet_name}': {exc}") from exc

    if df.empty:
        raise DataImportError("A aba selecionada está vazia.")
    df.columns = [str(c).strip() for c in df.columns]
    return df


def suggest_column(columns: List[str], hints: Tuple[str, ...]) -> int:
    """Retorna o índice em [NONE_OPTION, *columns] que melhor combina com os hints."""
    norm_cols = [normalize_text(c) for c in columns]
    for hint in hints:
        h = normalize_text(hint)
        for idx, col in enumerate(norm_cols):
            if h in col or col in h:
                return idx + 1  # +1 por causa do NONE_OPTION
    return 0


def build_monthly_from_mapping(
    df: pd.DataFrame,
    mapping: Dict[str, str],
) -> Tuple[List[MonthlyRecord], int]:
    """Constrói os 12 registros mensais a partir do mapeamento escolhido pelo usuário."""
    records = [MonthlyRecord(month_index=i) for i in range(12)]
    month_col = mapping.get("month", NONE_OPTION)
    imported_rows = 0

    for row_idx, (_, row) in enumerate(df.iterrows()):
        if month_col != NONE_OPTION:
            m_idx = parse_month_index(row[month_col])
            if m_idx is None:
                continue
        else:
            if row_idx >= 12:
                break
            m_idx = row_idx

        rec = records[m_idx]
        row_has_any = False

        for field_key in ("tr", "rr", "tt", "tmp", "giro", "a13", "a1h", "occ", "sol", "sai"):
            col = mapping.get(field_key, NONE_OPTION)
            if col != NONE_OPTION:
                val = parse_number(row[col])
                if val is not None:
                    setattr(rec, field_key, val)
                    row_has_any = True

        obs_col = mapping.get("obs", NONE_OPTION)
        if obs_col != NONE_OPTION and pd.notna(row[obs_col]):
            rec.obs = str(row[obs_col]).strip()

        if row_has_any:
            imported_rows += 1

    if imported_rows == 0:
        raise DataImportError(
            "Nenhuma linha válida foi importada. Verifique se a coluna de Mês e os indicadores foram mapeados corretamente."
        )
    return records, imported_rows


def build_boarding_from_mapping(
    df: pd.DataFrame,
    mapping: Dict[str, str],
) -> Tuple[List[BoardingRecord], int]:
    """Constrói os registros de Boarding por área a partir do mapeamento."""
    area_col = mapping.get("area", NONE_OPTION)
    if area_col == NONE_OPTION:
        raise DataImportError("Selecione obrigatoriamente a coluna que contém o nome da Área.")

    records: List[BoardingRecord] = []
    for _, row in df.iterrows():
        raw_area = row[area_col]
        if pd.isna(raw_area) or not str(raw_area).strip():
            continue

        rec = BoardingRecord(area=str(raw_area).strip())
        for field_key in ("n", "med", "avg", "p90", "over", "sla"):
            col = mapping.get(field_key, NONE_OPTION)
            if col != NONE_OPTION:
                setattr(rec, field_key, parse_number(row[col]))

        causa_col = mapping.get("causa", NONE_OPTION)
        if causa_col != NONE_OPTION and pd.notna(row[causa_col]):
            rec.causa = str(row[causa_col]).strip()

        records.append(rec)

    if not records:
        raise DataImportError("Nenhuma área válida foi encontrada na coluna selecionada.")
    return records, len(records)