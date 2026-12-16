from __future__ import annotations

import base64
import datetime as dt
import json
import os
import tempfile
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from etl import NONE_OPTION, normalize_text, suggest_column
from models import (
    BoardingRecord,
    DashboardState,
    MonthlyRecord,
    default_metas,
    empty_state,
)

# Ancora o diretório de persistência sempre na pasta do próprio projeto
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_STORAGE_DIR = BASE_DIR / "data"
DEFAULT_STORAGE_FILE = DEFAULT_STORAGE_DIR / "cc360_state.json"
GITHUB_REMOTE_PATH = "data/cc360_state.json"


class StorageError(Exception):
    """Erro controlado ao ler ou gravar estado persistido."""


@dataclass
class PersistedBundle:
    state: DashboardState
    monthly_mapping: Dict[str, str] = field(default_factory=dict)
    monthly_sheet: Optional[str] = None
    monthly_header_row: int = 0
    boarding_mapping: Dict[str, str] = field(default_factory=dict)
    boarding_sheet: Optional[str] = None
    boarding_header_row: int = 0
    last_updated: Optional[str] = None
    source_filename: Optional[str] = None


def _to_float_or_none(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _get_github_config() -> Optional[Tuple[str, str, str]]:
    """
    Lê credenciais opcionais do GitHub (via variáveis de ambiente ou st.secrets)
    para persistência permanente mesmo quando o Streamlit Cloud reinicia o contêiner.
    """
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPO", "").strip()
    branch = os.environ.get("GITHUB_BRANCH", "main").strip() or "main"

    if not token or not repo:
        try:
            import streamlit as st
            token = str(st.secrets.get("GITHUB_TOKEN", "")).strip()
            repo = str(st.secrets.get("GITHUB_REPO", "")).strip()
            branch = str(st.secrets.get("GITHUB_BRANCH", "main")).strip() or "main"
        except Exception:
            pass

    if token and repo:
        return token, repo, branch
    return None


def is_github_sync_enabled() -> bool:
    return _get_github_config() is not None


def _github_fetch_raw(token: str, repo: str, branch: str) -> Optional[str]:
    url = f"https://api.github.com/repos/{repo}/contents/{GITHUB_REMOTE_PATH}?ref={branch}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "CommandCenter360-Streamlit",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            content_b64 = payload.get("content", "")
            return base64.b64decode(content_b64).decode("utf-8")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise StorageError(f"Erro HTTP {exc.code} ao ler backup do GitHub.") from exc
    except Exception as exc:
        raise StorageError(f"Falha de conexão ao ler GitHub: {exc}") from exc


def _github_push_raw(raw_json: str, token: str, repo: str, branch: str) -> None:
    url = f"https://api.github.com/repos/{repo}/contents/{GITHUB_REMOTE_PATH}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
        "User-Agent": "CommandCenter360-Streamlit",
    }

    sha: Optional[str] = None
    get_req = urllib.request.Request(f"{url}?ref={branch}", headers=headers)
    try:
        with urllib.request.urlopen(get_req, timeout=8) as resp:
            existing = json.loads(resp.read().decode("utf-8"))
            sha = existing.get("sha")
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise StorageError(f"Erro HTTP {exc.code} ao consultar arquivo no GitHub.") from exc

    body: Dict[str, Any] = {
        "message": "chore(data): atualiza base e mapeamento de colunas Command Center 360",
        "content": base64.b64encode(raw_json.encode("utf-8")).decode("ascii"),
        "branch": branch,
    }
    if sha:
        body["sha"] = sha

    put_req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="PUT",
    )
    try:
        with urllib.request.urlopen(put_req, timeout=10):
            pass
    except Exception as exc:
        raise StorageError(f"Falha ao sincronizar estado no GitHub: {exc}") from exc


def serialize_bundle(bundle: PersistedBundle) -> str:
    """Serializa estado, metas e todas as configurações de colunas para JSON."""
    payload: Dict[str, Any] = {
        "version": 2,
        "last_updated": bundle.last_updated,
        "source_filename": bundle.source_filename,
        "monthly_mapping": dict(bundle.monthly_mapping),
        "monthly_sheet": bundle.monthly_sheet,
        "monthly_header_row": int(bundle.monthly_header_row),
        "boarding_mapping": dict(bundle.boarding_mapping),
        "boarding_sheet": bundle.boarding_sheet,
        "boarding_header_row": int(bundle.boarding_header_row),
        "state": {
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
        metas=metas,
        monthly=monthly,
        boarding=boarding,
    )

    m_map = {str(k): str(v) for k, v in data.get("monthly_mapping", {}).items()}
    b_map = {str(k): str(v) for k, v in data.get("boarding_mapping", {}).items()}

    return PersistedBundle(
        state=state,
        monthly_mapping=m_map,
        monthly_sheet=data.get("monthly_sheet"),
        monthly_header_row=int(data.get("monthly_header_row", 0) or 0),
        boarding_mapping=b_map,
        boarding_sheet=data.get("boarding_sheet"),
        boarding_header_row=int(data.get("boarding_header_row", 0) or 0),
        last_updated=data.get("last_updated"),
        source_filename=data.get("source_filename"),
    )


def save_bundle(bundle: PersistedBundle, path: Path = DEFAULT_STORAGE_FILE) -> None:
    """
    Grava o estado e os mapeamentos de forma atômica em disco local
    e, se configurado, sincroniza automaticamente com o repositório GitHub.
    """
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

    gh = _get_github_config()
    if gh is not None:
        token, repo, branch = gh
        _github_push_raw(serialized, token, repo, branch)


def load_bundle(path: Path = DEFAULT_STORAGE_FILE) -> PersistedBundle:
    """
    Carrega dados persistidos:
      1. Tenta o arquivo local (data/cc360_state.json).
      2. Se o disco local estiver vazio (ex.: reinício de contêiner no Streamlit Cloud),
         tenta restaurar do GitHub se configurado.
      3. Se nunca houve importação, inicia vazio (sem dados de teste).
    """
    if path.exists():
        try:
            raw = path.read_text(encoding="utf-8")
            return deserialize_bundle(raw)
        except Exception:
            pass

    gh = _get_github_config()
    if gh is not None:
        token, repo, branch = gh
        try:
            remote_raw = _github_fetch_raw(token, repo, branch)
            if remote_raw:
                bundle = deserialize_bundle(remote_raw)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(remote_raw, encoding="utf-8")
                return bundle
        except Exception:
            pass

    return PersistedBundle(state=empty_state())


def clear_storage(path: Path = DEFAULT_STORAGE_FILE) -> PersistedBundle:
    """Apaga os dados salvos (local e remoto, se ativo) e retorna estado vazio."""
    empty_bundle = PersistedBundle(state=empty_state())
    if path.exists():
        path.unlink()

    gh = _get_github_config()
    if gh is not None:
        token, repo, branch = gh
        try:
            _github_push_raw(serialize_bundle(empty_bundle), token, repo, branch)
        except Exception:
            pass

    return empty_bundle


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
