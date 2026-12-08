from __future__ import annotations

import datetime as dt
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


def parse_duration_days(value: object) -> Optional[float]:
    """
    Converte durações do Excel para dias decimais.
    Suporta:
      - datetime.datetime com base 1900 (ex.: 1900-01-05 23:22:00 -> 5,9736 dias)
      - datetime.time ou Timedelta (ex.: 05:47:00 -> 0,2409 dias)
      - strings 'HH:MM:SS' ou '1900-01-XX HH:MM:SS'
      - números já em dias decimais
    """
    if value is None or pd.isna(value):
        return None
    if isinstance(value, pd.Timedelta):
        return value.total_seconds() / 86400.0
    if isinstance(value, dt.datetime):
        epoch = dt.datetime(1899, 12, 30)
        if value.year <= 1905:
            return (value - epoch).total_seconds() / 86400.0
        return None
    if isinstance(value, dt.time):
        seconds = value.hour * 3600 + value.minute * 60 + value.second
        return seconds / 86400.0
    if isinstance(value, (int, float)):
        return float(value)

    s = str(value).strip()
    if s in ("", "-", "—", "nan", "None"):
        return None

    m_time = re.match(r"^(\d+):(\d{2})(?::(\d{2}))?$", s)
    if m_time:
        hours = int(m_time.group(1))
        minutes = int(m_time.group(2))
        seconds = int(m_time.group(3) or 0)
        return (hours * 3600 + minutes * 60 + seconds) / 86400.0

    try:
        parsed_dt = pd.to_datetime(s, errors="raise")
        if parsed_dt.year <= 1905:
            return (parsed_dt.to_pydatetime() - dt.datetime(1899, 12, 30)).total_seconds() / 86400.0
    except Exception:
        pass

    return parse_number(s)


def parse_duration_minutes(value: object) -> Optional[float]:
    """Converte durações do Excel para minutos decimais."""
    days = parse_duration_days(value)
    return days * 1440.0 if days is not None else None


def parse_clock_minutes(value: object) -> Optional[int]:
    """
    Converte horário do dia (ex.: '13:00', '16:14', datetime.time)
    em minutos desde 00:00 (ex.: 13:00 -> 780).
    """
    if value is None or pd.isna(value):
        return None
    if isinstance(value, (dt.datetime, dt.time)):
        return value.hour * 60 + value.minute

    s = str(value).strip()
    if s in ("", "-", "—", "nan", "None"):
        return None

    m = re.match(r"^(\d{1,2}):(\d{2})", s)
    if m:
        h, mn = int(m.group(1)), int(m.group(2))
        if 0 <= h <= 23 and 0 <= mn <= 59:
            return h * 60 + mn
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
                return idx + 1
    return 0


def _is_granular_dataset(df: pd.DataFrame, month_col: str) -> bool:
    """
    Detecta automaticamente se a planilha é analítica (1 linha por atendimento/alta,
    com vários registros repetidos no mesmo mês) ou já consolidada (1 linha por mês).
    """
    if month_col == NONE_OPTION:
        return len(df) > 12
    months = df[month_col].apply(parse_month_index).dropna()
    if months.empty:
        return False
    return months.value_counts().max() > 1


def _build_monthly_from_granular(
    df: pd.DataFrame,
    mapping: Dict[str, str],
) -> Tuple[List[MonthlyRecord], int]:
    """
    Agrega bases linha a linha (como a extração hospitalar de atendimentos/altas)
    para os 12 meses do painel:
      - TMP: média em dias de 'Tempo de Internação (Avg)'
      - Altas até 13h (%): proporção de altas com horário <= 13:00 (780 min)
      - Altas em até 1h (%): proporção de altas com tempo médica->hospitalar <= 60 min
      - Saídas / Solicitações: soma das colunas mapeadas
    """
    records = [MonthlyRecord(month_index=i) for i in range(12)]
    month_col = mapping.get("month", NONE_OPTION)
    if month_col == NONE_OPTION:
        raise DataImportError(
            "Sua planilha possui registros individuais por atendimento. "
            "Selecione obrigatoriamente a coluna de Mês (ex.: 'Alta Hospitalar.Mês Ano')."
        )

    df_work = df.copy()
    df_work["_m_idx"] = df_work[month_col].apply(parse_month_index)
    df_valid = df_work.dropna(subset=["_m_idx"]).copy()
    if df_valid.empty:
        raise DataImportError("Nenhum mês válido foi reconhecido na coluna de Mês selecionada.")

    df_valid["_m_idx"] = df_valid["_m_idx"].astype(int)
    imported_months = 0

    for m_idx, group in df_valid.groupby("_m_idx"):
        rec = records[int(m_idx)]
        month_has_data = False

        # TMP (dias)
        tmp_col = mapping.get("tmp", NONE_OPTION)
        if tmp_col != NONE_OPTION:
            tmp_days = group[tmp_col].apply(parse_duration_days).dropna()
            if not tmp_days.empty:
                rec.tmp = round(float(tmp_days.mean()), 2)
                month_has_data = True

        # Altas até 13h (%) -> aceita hora do dia ('13:00') ou percentual já pronto
        a13_col = mapping.get("a13", NONE_OPTION)
        if a13_col != NONE_OPTION:
            clock_mins = group[a13_col].apply(parse_clock_minutes).dropna()
            if not clock_mins.empty:
                rec.a13 = round(float((clock_mins <= 13 * 60).mean() * 100.0), 1)
                month_has_data = True
            else:
                nums = group[a13_col].apply(parse_number).dropna()
                if not nums.empty:
                    rec.a13 = round(float(nums.mean()), 1)
                    month_has_data = True

        # Altas em até 1h (%) -> aceita duração ('00:38:00') ou percentual já pronto
        a1h_col = mapping.get("a1h", NONE_OPTION)
        if a1h_col != NONE_OPTION:
            dur_mins = group[a1h_col].apply(parse_duration_minutes).dropna()
            if not dur_mins.empty:
                rec.a1h = round(float((dur_mins <= 60.0).mean() * 100.0), 1)
                month_has_data = True
            else:
                nums = group[a1h_col].apply(parse_number).dropna()
                if not nums.empty:
                    rec.a1h = round(float(nums.mean()), 1)
                    month_has_data = True

        # Indicadores de tempo em minutos (média do mês)
        for key in ("tr", "rr", "tt"):
            col = mapping.get(key, NONE_OPTION)
            if col != NONE_OPTION:
                vals = group[col].apply(parse_duration_minutes).dropna()
                if not vals.empty:
                    setattr(rec, key, round(float(vals.mean()), 1))
                    month_has_data = True

        # Indicadores percentuais/taxas (média do mês)
        for key in ("giro", "occ"):
            col = mapping.get(key, NONE_OPTION)
            if col != NONE_OPTION:
                vals = group[col].apply(parse_number).dropna()
                if not vals.empty:
                    setattr(rec, key, round(float(vals.mean()), 1))
                    month_has_data = True

        # Contadores auxiliares (soma no mês)
        for key in ("sol", "sai"):
            col = mapping.get(key, NONE_OPTION)
            if col != NONE_OPTION:
                vals = group[col].apply(parse_number).dropna()
                if not vals.empty:
                    setattr(rec, key, float(vals.sum()))
                    month_has_data = True

        if month_has_data:
            imported_months += 1

    if imported_months == 0:
        raise DataImportError("Não foi possível calcular nenhum indicador a partir das colunas selecionadas.")
    return records, imported_months


def build_monthly_from_mapping(
    df: pd.DataFrame,
    mapping: Dict[str, str],
) -> Tuple[List[MonthlyRecord], int]:
    """
    Constrói os 12 registros mensais a partir do mapeamento escolhido pelo usuário.
    Detecta automaticamente se a planilha é analítica (paciente a paciente) ou consolidada (1 linha por mês).
    """
    month_col = mapping.get("month", NONE_OPTION)
    if _is_granular_dataset(df, month_col):
        return _build_monthly_from_granular(df, mapping)

    records = [MonthlyRecord(month_index=i) for i in range(12)]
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
                val = parse_duration_days(row[col]) if field_key == "tmp" else parse_number(row[col])
                if val is not None:
                    setattr(rec, field_key, round(val, 2) if field_key == "tmp" else val)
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
