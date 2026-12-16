from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Literal, Optional, Tuple

Direction = Literal["max", "min", "range"]
StatusType = Literal["good", "warn", "crit", "none"]

MONTHS_SHORT: Tuple[str, ...] = (
    "Jan", "Fev", "Mar", "Abr", "Mai", "Jun",
    "Jul", "Ago", "Set", "Out", "Nov", "Dez",
)
MONTHS_FULL: Tuple[str, ...] = (
    "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
    "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro",
)

STATUS_LABELS: Dict[StatusType, str] = {
    "good": "Na meta",
    "warn": "Atenção",
    "crit": "Fora da meta",
    "none": "Sem dado",
}

STATUS_COLORS: Dict[StatusType, str] = {
    "good": "#0ca30c",
    "warn": "#fab219",
    "crit": "#d03b3b",
    "none": "#66727e",
}


@dataclass(frozen=True)
class KpiDefinition:
    id: str
    name: str
    unit: str
    decimals: int
    direction: Direction
    read: str
    numerator: str
    denominator: str
    obs: str


KPIS: Tuple[KpiDefinition, ...] = (
    KpiDefinition("tr", "Tempo até reserva", "min", 0, "max", "Tempo da solicitação à reserva", "Hora da solicitação", "Hora da reserva", "Usar registro eletrônico e segmentar por origem"),
    KpiDefinition("rr", "Reserva até reocupação", "min", 0, "max", "Tempo da reserva à entrada efetiva", "Hora da reserva", "Entrada física no leito", "Separar leito pronto e transporte"),
    KpiDefinition("tt", "Tempo total até internação", "min", 0, "max", "Tempo total da solicitação à entrada", "Hora da solicitação", "Entrada física no leito", "Acompanhar mediana e P90"),
    KpiDefinition("tmp", "TMP", "dias", 1, "max", "Permanência média", "Pacientes-dia", "Saídas no período", "Mesmo perímetro e período; separar perfis"),
    KpiDefinition("giro", "Giro de leitos", "saídas/leito", 1, "min", "Saídas por leito operacional médio", "Saídas no período", "Média de leitos operacionais", "Acompanhar período e unidade"),
    KpiDefinition("a13", "Altas até 13h", "%", 0, "min", "Saída física até 13h", "Saídas físicas até 13h", "Total de saídas por alta", "Excluir óbitos e transferências conforme regra aprovada"),
    KpiDefinition("a1h", "Altas em até 1h", "%", 0, "min", "Saída física até 60 min da alta médica", "Saídas até 60 min da alta médica", "Altas elegíveis", "Definir exceções e timestamps"),
    KpiDefinition("occ", "Ocupação operacional", "%", 0, "range", "Pacientes-dia / leitos-dia operacionais", "Pacientes-dia", "Leitos-dia operacionais", "Não usar leitos instalados no denominador"),
)

KPI_MAP: Dict[str, KpiDefinition] = {k.id: k for k in KPIS}


@dataclass
class MonthlyRecord:
    month_index: int
    tr: Optional[float] = None
    rr: Optional[float] = None
    tt: Optional[float] = None
    tmp: Optional[float] = None
    giro: Optional[float] = None
    a13: Optional[float] = None
    a1h: Optional[float] = None
    occ: Optional[float] = None
    sol: Optional[float] = None
    sai: Optional[float] = None
    obs: str = ""

    def has_kpi_data(self) -> bool:
        return any(getattr(self, k.id) is not None for k in KPIS)


@dataclass
class BoardingRecord:
    area: str
    n: Optional[float] = None
    med: Optional[float] = None
    avg: Optional[float] = None
    p90: Optional[float] = None
    over: Optional[float] = None
    sla: Optional[float] = None
    causa: str = ""


@dataclass
class DecisionResult:
    title: str
    signal: str
    action: str
    owner: str
    status: StatusType
    evidence: str


@dataclass
class DashboardState:
    metas: Dict[str, Tuple[Optional[float], Optional[float]]]
    monthly: List[MonthlyRecord] = field(default_factory=list)
    boarding: List[BoardingRecord] = field(default_factory=list)

    def has_any_data(self) -> bool:
        has_m = any(r.has_kpi_data() for r in self.monthly)
        has_b = any(b.p90 is not None or b.n is not None for b in self.boarding)
        return has_m or has_b


def default_metas() -> Dict[str, Tuple[Optional[float], Optional[float]]]:
    return {
        "tr": (None, 30.0),
        "rr": (None, 60.0),
        "tt": (None, 120.0),
        "tmp": (None, 4.5),
        "giro": (6.5, None),
        "a13": (30.0, None),
        "a1h": (60.0, None),
        "occ": (80.0, 90.0),
    }


def empty_state() -> DashboardState:
    """Retorna uma estrutura limpa, sem nenhum dado fictício ou de teste."""
    return DashboardState(
        metas=default_metas(),
        monthly=[MonthlyRecord(month_index=i) for i in range(12)],
        boarding=[],
    )


def fmt_br(val: Optional[float], decimals: int = 0) -> str:
    if val is None:
        return "—"
    formatted = f"{val:,.{decimals}f}"
    return formatted.replace(",", "X").replace(".", ",").replace("X", ".")


def evaluate_status(
    kpi: KpiDefinition,
    value: Optional[float],
    meta: Tuple[Optional[float], Optional[float]],
) -> StatusType:
    if value is None:
        return "none"
    lo, hi = meta
    if kpi.direction == "max":
        if hi is None:
            return "none"
        return "good" if value <= hi else ("warn" if value <= hi * 1.1 else "crit")
    if kpi.direction == "min":
        if lo is None:
            return "none"
        return "good" if value >= lo else ("warn" if value >= lo * 0.9 else "crit")
    if lo is None or hi is None:
        return "none"
    if lo <= value <= hi:
        return "good"
    diff = (lo - value) / lo if value < lo else (value - hi) / hi
    return "warn" if diff <= 0.05 else "crit"


def meta_text(kpi: KpiDefinition, meta: Tuple[Optional[float], Optional[float]]) -> str:
    unit_suffix = "%" if kpi.unit == "%" else f" {kpi.unit}"
    lo, hi = meta
    if kpi.direction == "max":
        return "Meta não definida" if hi is None else f"Meta ≤ {fmt_br(hi, kpi.decimals)}{unit_suffix}"
    if kpi.direction == "min":
        return "Meta não definida" if lo is None else f"Meta ≥ {fmt_br(lo, kpi.decimals)}{unit_suffix}"
    if lo is None or hi is None:
        return "Faixa não definida"
    return f"Faixa {fmt_br(lo, kpi.decimals)}–{fmt_br(hi, kpi.decimals)}{unit_suffix}"


def evaluate_decisions(state: DashboardState, month_idx: int) -> List[DecisionResult]:
    rec = state.monthly[month_idx] if 0 <= month_idx < 12 else None
    results: List[DecisionResult] = []

    # 1. Boarding crescente
    valid_b = [b for b in state.boarding if b.p90 is not None]
    over_b = [b for b in valid_b if b.sla is not None and b.p90 is not None and b.p90 > b.sla]
    if not valid_b:
        st_b, ev_b = "none", "Importe a planilha de boarding por área para ativar este indicador."
    elif over_b:
        st_b = "crit"
        ev_b = "; ".join(f"{b.area} (P90 {fmt_br(b.p90, 1)} h; SLA {fmt_br(b.sla, 0)} h)" for b in over_b) + "."
    else:
        st_b, ev_b = "good", "Todas as áreas com P90 dentro do SLA."
    results.append(DecisionResult("Boarding crescente", "P90 acima da meta", "Repriorizar pacientes e escalar gargalos", "CC + lideranças assistenciais", st_b, ev_b))

    # 2. Reserva -> reocupação elevada
    kr = KPI_MAP["rr"]
    vr = rec.rr if rec else None
    sr = evaluate_status(kr, vr, state.metas["rr"])
    if vr is None or sr == "none":
        st_r, ev_r = "none", "Sem dado ou meta para o mês."
    elif sr == "good":
        st_r, ev_r = "good", f"{fmt_br(vr, 0)} min, dentro da meta ({meta_text(kr, state.metas['rr'])})."
    else:
        st_r, ev_r = "crit", f"{fmt_br(vr, 0)} min em {MONTHS_FULL[month_idx]}. {meta_text(kr, state.metas['rr'])}."
    results.append(DecisionResult("Reserva → reocupação elevada", "Tempo acima da meta", "Identificar atraso: leito, transporte ou admissão", "CC + serviços de apoio", st_r, ev_r))

    # 3. Altas tardias
    ka = KPI_MAP["a13"]
    va = rec.a13 if rec else None
    sa = evaluate_status(ka, va, state.metas["a13"])
    if va is None or sa == "none":
        st_a, ev_a = "none", "Sem dado ou meta para o mês."
    elif sa == "good":
        st_a, ev_a = "good", f"{fmt_br(va, 0)}% de altas até 13h, na meta."
    else:
        st_a, ev_a = "crit", f"{fmt_br(va, 0)}% de altas até 13h. {meta_text(ka, state.metas['a13'])}."
    results.append(DecisionResult("Altas tardias", "% até 13h abaixo da meta", "Atuar nas barreiras de alta previstas", "Equipes assistenciais + CC", st_a, ev_a))

    # 4. TMP elevada (2 altas seguidas)
    if month_idx >= 2:
        t_vals = [state.monthly[j].tmp for j in (month_idx - 2, month_idx - 1, month_idx)]
    else:
        t_vals = [None, None, None]

    if any(v is None for v in t_vals):
        st_t, ev_t = "none", "São necessários 3 meses consecutivos com TMP."
    elif t_vals[0] < t_vals[1] < t_vals[2]:  # type: ignore[operator]
        st_t = "crit"
        ev_t = "TMP subiu 2 meses seguidos: " + " → ".join(fmt_br(v, 1) for v in t_vals) + " dias."
    else:
        st_t = "good"
        ev_t = "TMP sem alta consecutiva: " + " → ".join(fmt_br(v, 1) for v in t_vals) + " dias."
    results.append(DecisionResult("TMP elevada", "Tendência mensal de aumento", "Analisar perfil e barreiras de desospitalização", "Gestão assistencial", st_t, ev_t))

    # 5. Bloqueios persistentes
    results.append(DecisionResult("Bloqueios persistentes", "Leitos indisponíveis", "Revisar causa, responsável e prazo", "CC + apoio", "none", "Inclua uma planilha de bloqueios com causa, responsável e prazo para ativar este sinal."))

    rank: Dict[StatusType, int] = {"crit": 0, "warn": 1, "good": 2, "none": 3}
    return sorted(results, key=lambda d: rank[d.status])
