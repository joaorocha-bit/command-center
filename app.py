from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from etl import (
    NONE_OPTION,
    DataImportError,
    build_boarding_from_mapping,
    build_monthly_from_mapping,
    list_excel_sheets,
    load_dataframe,
)
from models import (
    KPIS,
    KPI_MAP,
    MONTHS_FULL,
    MONTHS_SHORT,
    STATUS_COLORS,
    STATUS_LABELS,
    DashboardState,
    KpiDefinition,
    StatusType,
    evaluate_decisions,
    evaluate_status,
    fmt_br,
    meta_text,
)
from storage import (
    PersistedBundle,
    StorageError,
    clear_storage,
    deserialize_bundle,
    is_github_sync_enabled,
    load_bundle,
    resolve_column_index,
    save_bundle,
    serialize_bundle,
)

st.set_page_config(
    page_title="Command Center 360°",
    page_icon="🏥",
    layout="wide",
)

MONTHLY_FIELDS_SPEC: List[Tuple[str, str, Tuple[str, ...]]] = [
    ("month", "Mês (opcional — sem mês, usa ordem Jan..Dez)", ("mes", "month", "competencia", "data")),
    ("tr", "Tempo até reserva (min)", ("reserva", "tr", "tempoatereserva")),
    ("rr", "Reserva até reocupação (min)", ("reocupacao", "rr", "reservareocup")),
    ("tt", "Tempo total até internação (min)", ("total", "tt", "internacao")),
    ("tmp", "TMP (dias)", ("tmp", "permanencia", "tempodeinternacao")),
    ("giro", "Giro de leitos", ("giro",)),
    ("a13", "Altas até 13h (%)", ("13h", "a13", "alta13", "altahospitalarhoraminuto")),
    ("a1h", "Altas em até 1h (%)", ("1h", "60min", "a1h", "entrealtamedica")),
    ("occ", "Ocupação operacional (%)", ("ocupacao", "occ", "taxa")),
    ("sol", "Solicitações / Internações (auxiliar)", ("solicitac", "sol", "qtdeatendimentos")),
    ("sai", "Saídas / Altas (auxiliar)", ("saida", "sai", "qtdealtas")),
    ("obs", "Observações", ("obs", "comentario")),
]

BOARDING_FIELDS_SPEC: List[Tuple[str, str, Tuple[str, ...]]] = [
    ("area", "Nome da Área (obrigatório)", ("area", "unidade", "setor")),
    ("n", "Pacientes aguardando", ("aguardando", "qtd", "pacientes", "n")),
    ("med", "Mediana (h)", ("mediana", "med")),
    ("avg", "Média (h)", ("media", "avg")),
    ("p90", "P90 (h)", ("p90", "percentil")),
    ("over", "Acima do SLA (qtd)", ("acima", "over", "fora")),
    ("sla", "SLA da área (h)", ("sla", "meta")),
    ("causa", "Causa principal", ("causa", "motivo", "gargalo")),
]


def init_bundle() -> PersistedBundle:
    if "cc_bundle" not in st.session_state:
        st.session_state.cc_bundle = load_bundle()
    if "selected_kpi" not in st.session_state:
        st.session_state.selected_kpi = "rr"
    return st.session_state.cc_bundle


def persist_now(bundle: PersistedBundle) -> bool:
    try:
        save_bundle(bundle)
        return True
    except StorageError as err:
        st.error(f"Erro ao salvar dados permanentemente: {err}")
        return False


def get_available_months(state: DashboardState) -> List[int]:
    return [r.month_index for r in state.monthly if r.has_kpi_data()]


def render_trend_chart(state: DashboardState, kpi: KpiDefinition, month_idx: int) -> go.Figure:
    vals = [getattr(r, kpi.id) for r in state.monthly]
    lo, hi = state.metas[kpi.id]

    fig = go.Figure()

    if kpi.direction == "range" and lo is not None and hi is not None:
        fig.add_hrect(
            y0=lo, y1=hi, fillcolor="rgba(42, 120, 214, 0.12)", line_width=0,
            annotation_text=f"Faixa {fmt_br(lo, 0)}–{fmt_br(hi, 0)}", annotation_position="top right",
        )
    else:
        target = hi if kpi.direction == "max" else lo
        if target is not None:
            op = "≤" if kpi.direction == "max" else "≥"
            fig.add_hline(
                y=target, line_dash="dash", line_color="#66727e",
                annotation_text=f"Meta {op} {fmt_br(target, kpi.decimals)}", annotation_position="top right",
            )

    fig.add_trace(
        go.Scatter(
            x=list(MONTHS_SHORT),
            y=vals,
            mode="lines+markers",
            name=kpi.name,
            line={"color": "#2a78d6", "width": 2.5},
            marker={"size": [11 if i == month_idx else 6 for i in range(12)], "color": "#2a78d6"},
            hovertemplate="%{x}: <b>%{y}</b> " + kpi.unit + "<extra></extra>",
        )
    )
    fig.update_layout(
        margin={"l": 20, "r": 20, "t": 30, "b": 20},
        height=300,
        yaxis_title=kpi.unit,
        xaxis_title=None,
        showlegend=False,
    )
    return fig


def render_boarding_chart(state: DashboardState, sort_by_gap: bool) -> go.Figure:
    rows = [b for b in state.boarding if b.p90 is not None]
    if sort_by_gap:
        rows.sort(key=lambda b: (b.p90 or 0) - (b.sla or 0), reverse=False)
    else:
        rows = list(reversed(rows))

    areas = [b.area for b in rows]
    p90s = [b.p90 for b in rows]
    slas = [b.sla for b in rows]
    colors = [
        "#d03b3b" if (b.sla is not None and b.p90 is not None and b.p90 > b.sla) else "#2a78d6"
        for b in rows
    ]

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            y=areas, x=p90s, orientation="h", name="P90 (h)", marker_color=colors,
            text=[f"{fmt_br(v, 1)} h" for v in p90s], textposition="outside",
        )
    )
    fig.add_trace(
        go.Scatter(
            y=areas, x=slas, mode="markers", name="SLA (h)",
            marker={"symbol": "line-ns-open", "size": 16, "line": {"width": 3, "color": "#101820"}},
        )
    )
    fig.update_layout(
        margin={"l": 10, "r": 40, "t": 20, "b": 20},
        height=max(260, len(rows) * 38),
        xaxis_title="Horas",
        legend={"orientation": "h", "y": 1.12},
    )
    return fig


def render_painel(state: DashboardState, month_idx: int) -> None:
    rec = state.monthly[month_idx]
    prev_rec = state.monthly[month_idx - 1] if month_idx > 0 else None

    statuses: Dict[str, StatusType] = {
        k.id: evaluate_status(k, getattr(rec, k.id), state.metas[k.id]) for k in KPIS
    }
    c_good = sum(1 for s in statuses.values() if s == "good")
    c_warn = sum(1 for s in statuses.values() if s == "warn")
    c_crit = sum(1 for s in statuses.values() if s == "crit")

    col_sum, col_flt = st.columns([2, 1])
    col_sum.markdown(
        f"**{MONTHS_FULL[month_idx]}** · {len(KPIS)} indicadores: "
        f"🟢 {c_good} na meta · 🟡 {c_warn} em atenção · 🔴 {c_crit} fora da meta"
    )
    status_filter = col_flt.selectbox(
        "Filtrar por status",
        options=["all", "crit", "warn", "good"],
        format_func=lambda x: {"all": "Todos", "crit": "Fora da meta", "warn": "Atenção", "good": "Na meta"}[x],
        label_visibility="collapsed",
    )

    st.subheader("Acesso ao leito")
    filtered_kpis = [k for k in KPIS if status_filter == "all" or statuses[k.id] == status_filter]
    if not filtered_kpis:
        st.info(f"Nenhum indicador neste filtro em {MONTHS_FULL[month_idx]}.")
    else:
        cols = st.columns(4)
        for idx, kpi in enumerate(filtered_kpis):
            val = getattr(rec, kpi.id)
            prev_val = getattr(prev_rec, kpi.id) if prev_rec else None
            st_k = statuses[kpi.id]
            delta_str: Optional[str] = None
            if val is not None and prev_val is not None:
                diff = val - prev_val
                sign = "+" if diff > 0 else ""
                delta_str = f"{sign}{fmt_br(diff, kpi.decimals)} vs {MONTHS_SHORT[month_idx - 1]}"

            with cols[idx % 4]:
                with st.container(border=True):
                    st.caption(f"{kpi.name} · **{STATUS_LABELS[st_k]}**")
                    st.metric(
                        label=meta_text(kpi, state.metas[kpi.id]),
                        value=f"{fmt_br(val, kpi.decimals)} {kpi.unit}",
                        delta=delta_str,
                        delta_color="inverse" if kpi.direction == "max" else "normal",
                    )

    st.divider()

    c_left, c_right = st.columns([1.2, 1.0])
    with c_left:
        st.subheader("Tendência mensal")
        selected_id = st.selectbox(
            "Indicador para detalhar",
            options=[k.id for k in KPIS],
            format_func=lambda kid: KPI_MAP[kid].name,
            key="selected_kpi",
        )
        kpi_sel = KPI_MAP[selected_id]
        st.plotly_chart(render_trend_chart(state, kpi_sel, month_idx), use_container_width=True)
        with st.expander("Ficha técnica do indicador"):
            st.markdown(
                f"- **Leitura:** {kpi_sel.read} ({kpi_sel.unit})\n"
                f"- **Numerador / Início:** {kpi_sel.numerator}\n"
                f"- **Denominador / Fim:** {kpi_sel.denominator}\n"
                f"- **Observação:** {kpi_sel.obs}"
            )

    with c_right:
        st.subheader("Boarding por área")
        sort_gap = st.toggle("Ordenar por maior excesso sobre o SLA", value=True)
        if any(b.p90 is not None for b in state.boarding):
            st.plotly_chart(render_boarding_chart(state, sort_gap), use_container_width=True)
            with st.expander("Detalhes e causas por área"):
                df_b = pd.DataFrame([
                    {
                        "Área": b.area, "Aguardando": b.n, "Mediana (h)": b.med,
                        "Média (h)": b.avg, "P90 (h)": b.p90, "SLA (h)": b.sla, "Causa": b.causa,
                    }
                    for b in state.boarding
                ])
                st.dataframe(df_b, use_container_width=True, hide_index=True)
        else:
            st.info("Nenhum dado de boarding importado. Carregue na aba **Dados & Importação**.")

    st.divider()

    st.subheader("Decisões proativas")
    decisions = evaluate_decisions(state, month_idx)
    for dec in decisions:
        color = STATUS_COLORS[dec.status]
        badge = "Acionar" if dec.status == "crit" else ("Sem alerta" if dec.status == "good" else "Sem dados")
        with st.container(border=True):
            d1, d2, d3 = st.columns([1.4, 1.2, 0.8])
            d1.markdown(
                f"<span style='color:{color};font-weight:600'>● {badge}</span> — **{dec.title}**\n\n{dec.evidence}",
                unsafe_allow_html=True,
            )
            d2.markdown(f"**Ação sugerida**\n\n{dec.action}")
            d3.markdown(f"**Responsável**\n\n{dec.owner}")


def _render_saved_mapping_summary(bundle: PersistedBundle) -> None:
    """Exibe permanentemente as últimas colunas salvas pelo usuário."""
    has_m = any(v != NONE_OPTION for v in bundle.monthly_mapping.values())
    has_b = any(v != NONE_OPTION for v in bundle.boarding_mapping.values())

    with st.expander("Configuração de colunas salva atualmente", expanded=True):
        if bundle.last_updated:
            src = f" · Último arquivo: `{bundle.source_filename}`" if bundle.source_filename else ""
            st.caption(f"Salvo em: **{bundle.last_updated}**{src}")
        else:
            st.caption("Nenhuma importação salva ainda. Assim que você aplicar sua planilha, o mapeamento ficará gravado aqui.")

        c1, c2 = st.columns(2)
        with c1:
            st.markdown("**Indicadores Mensais**")
            if has_m:
                label_map = {k: lbl.split(" (")[0] for k, lbl, _ in MONTHLY_FIELDS_SPEC}
                rows = [
                    {"Indicador": label_map.get(k, k), "Coluna Excel Salva": v}
                    for k, v in bundle.monthly_mapping.items()
                    if v != NONE_OPTION
                ]
                st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
            else:
                st.info("Nenhuma coluna mapeada ainda.")

        with c2:
            st.markdown("**Boarding por Área**")
            if has_b:
                label_map_b = {k: lbl.split(" (")[0] for k, lbl, _ in BOARDING_FIELDS_SPEC}
                rows_b = [
                    {"Campo": label_map_b.get(k, k), "Coluna Excel Salva": v}
                    for k, v in bundle.boarding_mapping.items()
                    if v != NONE_OPTION
                ]
                st.dataframe(pd.DataFrame(rows_b), use_container_width=True, hide_index=True)
            else:
                st.info("Nenhuma coluna mapeada ainda.")


def render_mapper_ui(bundle: PersistedBundle) -> None:
    state = bundle.state
    st.subheader("Importar Excel / CSV e Mapeamento de Colunas")

    if is_github_sync_enabled():
        st.success("Persistência permanente ativa (Disco + Sincronização automática com GitHub).")
    else:
        st.info(
            "Os dados e o mapeamento de colunas ficam salvos em `data/cc360_state.json`. "
            "Para manter os dados mesmo se o servidor gratuito do Streamlit Cloud reiniciar, configure "
            "`GITHUB_TOKEN` e `GITHUB_REPO` nos *Secrets* do app ou use o backup `.json` abaixo."
        )

    _render_saved_mapping_summary(bundle)

    b1, b2, b3 = st.columns([1.2, 1.2, 1.6])
    with b1.popover("Limpar dados salvos", use_container_width=True):
        st.warning("Isso apagará a base importada e as colunas salvas.")
        if st.button("Confirmar limpeza total", type="primary", use_container_width=True):
            st.session_state.cc_bundle = clear_storage()
            st.rerun()

    b2.download_button(
        label="Baixar backup (.json)",
        data=serialize_bundle(bundle),
        file_name="command_center_360_dados.json",
        mime="application/json",
        use_container_width=True,
        help="Baixa um arquivo com seus dados, metas e colunas salvas.",
    )

    with b3.popover("Carregar backup (.json)", use_container_width=True):
        backup_file = st.file_uploader("Selecione um arquivo .json", type=["json"], key="restore_json")
        if backup_file is not None:
            try:
                restored = deserialize_bundle(backup_file.getvalue().decode("utf-8"))
                if persist_now(restored):
                    st.session_state.cc_bundle = restored
                    st.success("Backup carregado e salvo permanentemente!")
                    st.rerun()
            except StorageError as err:
                st.error(str(err))

    tab_m, tab_b, tab_metas = st.tabs(["1. Indicadores Mensais", "2. Boarding por Área", "3. Ajustar Metas"])

    # --- Mapeador Mensal ---
    with tab_m:
        up_m = st.file_uploader(
            "Planilha de Indicadores Mensais (.xlsx, .xls, .csv)",
            type=["xlsx", "xls", "csv"],
            key="up_m",
        )
        if up_m is not None:
            file_bytes = up_m.getvalue()
            try:
                sheets = list_excel_sheets(file_bytes, up_m.name)
                default_sheet_idx = sheets.index(bundle.monthly_sheet) if bundle.monthly_sheet in sheets else 0
                c1, c2 = st.columns(2)
                sheet = c1.selectbox("Aba da planilha", sheets, index=default_sheet_idx, key="sheet_m")
                header_row = c2.number_input(
                    "Linha do cabeçalho (0 = primeira linha)",
                    min_value=0,
                    max_value=20,
                    value=int(bundle.monthly_header_row),
                    key="hdr_m",
                )
                df = load_dataframe(file_bytes, up_m.name, sheet, int(header_row))

                st.write("**Pré-visualização (5 primeiras linhas):**")
                st.dataframe(df.head(5), use_container_width=True)

                options = [NONE_OPTION] + list(df.columns)
                st.write("**Onde está cada informação no seu arquivo?** *(carregado com suas últimas colunas salvas)*")
                mapping: Dict[str, str] = {}
                grid = st.columns(3)
                for idx, (key, label, hints) in enumerate(MONTHLY_FIELDS_SPEC):
                    saved_col = bundle.monthly_mapping.get(key)
                    default_idx = resolve_column_index(list(df.columns), saved_col, hints)
                    mapping[key] = grid[idx % 3].selectbox(label, options, index=default_idx, key=f"map_m_{key}")

                c_btn1, c_btn2 = st.columns(2)
                if c_btn1.button("Aplicar e salvar dados mensais", type="primary", use_container_width=True):
                    records, count = build_monthly_from_mapping(df, mapping)
                    state.monthly = records
                    bundle.monthly_mapping = dict(mapping)
                    bundle.monthly_sheet = sheet
                    bundle.monthly_header_row = int(header_row)
                    bundle.source_filename = up_m.name
                    if persist_now(bundle):
                        st.success(f"{count} mês(es) importado(s) e salvos permanentemente!")

                if c_btn2.button("Salvar apenas configuração de colunas", use_container_width=True):
                    bundle.monthly_mapping = dict(mapping)
                    bundle.monthly_sheet = sheet
                    bundle.monthly_header_row = int(header_row)
                    if persist_now(bundle):
                        st.success("Configuração de colunas salva!")
            except DataImportError as err:
                st.error(str(err))

    # --- Mapeador Boarding ---
    with tab_b:
        up_b = st.file_uploader(
            "Planilha de Boarding por Área (.xlsx, .xls, .csv)",
            type=["xlsx", "xls", "csv"],
            key="up_b",
        )
        if up_b is not None:
            file_bytes = up_b.getvalue()
            try:
                sheets = list_excel_sheets(file_bytes, up_b.name)
                default_b_sheet_idx = sheets.index(bundle.boarding_sheet) if bundle.boarding_sheet in sheets else 0
                c1, c2 = st.columns(2)
                sheet = c1.selectbox("Aba da planilha", sheets, index=default_b_sheet_idx, key="sheet_b")
                header_row = c2.number_input(
                    "Linha do cabeçalho (0 = primeira linha)",
                    min_value=0,
                    max_value=20,
                    value=int(bundle.boarding_header_row),
                    key="hdr_b",
                )
                df = load_dataframe(file_bytes, up_b.name, sheet, int(header_row))

                st.dataframe(df.head(5), use_container_width=True)

                options = [NONE_OPTION] + list(df.columns)
                mapping_b: Dict[str, str] = {}
                grid = st.columns(3)
                for idx, (key, label, hints) in enumerate(BOARDING_FIELDS_SPEC):
                    saved_col = bundle.boarding_mapping.get(key)
                    default_idx = resolve_column_index(list(df.columns), saved_col, hints)
                    mapping_b[key] = grid[idx % 3].selectbox(label, options, index=default_idx, key=f"map_b_{key}")

                c_b1, c_b2 = st.columns(2)
                if c_b1.button("Aplicar e salvar dados de Boarding", type="primary", use_container_width=True):
                    b_records, count = build_boarding_from_mapping(df, mapping_b)
                    state.boarding = b_records
                    bundle.boarding_mapping = dict(mapping_b)
                    bundle.boarding_sheet = sheet
                    bundle.boarding_header_row = int(header_row)
                    bundle.source_filename = up_b.name
                    if persist_now(bundle):
                        st.success(f"{count} área(s) importada(s) e salvas permanentemente!")

                if c_b2.button("Salvar apenas colunas de Boarding", use_container_width=True):
                    bundle.boarding_mapping = dict(mapping_b)
                    bundle.boarding_sheet = sheet
                    bundle.boarding_header_row = int(header_row)
                    if persist_now(bundle):
                        st.success("Configuração de colunas de Boarding salva!")
            except DataImportError as err:
                st.error(str(err))

    # --- Ajuste de Metas ---
    with tab_metas:
        st.caption("As metas definem as cores de status e os alertas de decisões proativas.")
        for kpi in KPIS:
            lo, hi = state.metas[kpi.id]
            c1, c2, c3 = st.columns([2, 1, 1])
            c1.markdown(f"**{kpi.name}** ({kpi.unit})")
            new_lo = c2.number_input(
                "Mínimo", value=float(lo) if lo is not None else 0.0,
                disabled=(kpi.direction == "max"), key=f"lo_{kpi.id}",
            )
            new_hi = c3.number_input(
                "Máximo", value=float(hi) if hi is not None else 0.0,
                disabled=(kpi.direction == "min"), key=f"hi_{kpi.id}",
            )
            state.metas[kpi.id] = (
                None if kpi.direction == "max" else new_lo,
                None if kpi.direction == "min" else new_hi,
            )
        if st.button("Salvar metas", type="primary"):
            if persist_now(bundle):
                st.success("Metas salvas permanentemente!")


def render_dictionary() -> None:
    st.subheader("Dicionário · Regras de Medição")
    rows = [
        {
            "Indicador": k.name, "Unidade": k.unit, "Leitura executiva": k.read,
            "Numerador / Início": k.numerator, "Denominador / Fim": k.denominator, "Observação": k.obs,
        }
        for k in KPIS
    ]
    rows.append({
        "Indicador": "Boarding P90", "Unidade": "horas", "Leitura executiva": "Percentil 90 das esperas nas áreas",
        "Numerador / Início": "Hora da indicação/transferência", "Denominador / Fim": "Hora de entrada no destino",
        "Observação": "Definir marco inicial específico por área; P90",
    })
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)


def main() -> None:
    bundle = init_bundle()
    state = bundle.state

    h1, h2 = st.columns([3, 1])
    h1.title("Command Center 360° | Gestão do Fluxo")
    if state.has_any_data():
        info_txt = f"Base salva ({bundle.last_updated})" if bundle.last_updated else "Base carregada"
        h2.success(info_txt)
    else:
        h2.info("Aguardando importação de base")

    with st.sidebar:
        page = st.radio("Navegação", ["Painel", "Dados & Importação", "Dicionário"])
        avail_months = get_available_months(state)
        if avail_months:
            month_idx = st.selectbox(
                "Mês de análise",
                options=avail_months,
                index=len(avail_months) - 1,
                format_func=lambda i: MONTHS_FULL[i],
            )
        else:
            month_idx = -1

    if page == "Painel":
        if month_idx < 0:
            st.info(
                "Nenhuma base carregada no momento. Acesse **Dados & Importação** no menu lateral "
                "para subir sua planilha Excel/CSV e mapear as colunas."
            )
        else:
            render_painel(state, month_idx)
    elif page == "Dados & Importação":
        render_mapper_ui(bundle)
    else:
        render_dictionary()


if __name__ == "__main__":
    main()
