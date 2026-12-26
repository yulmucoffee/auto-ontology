# SPDX-License-Identifier: Apache-2.0

"""Decode 공통코드 (shared code table) values into column descriptions.

Korean in-house systems keep the meaning of nearly every code column in one
shared table -- ``TB_COMM_CD(GRP_CD, CD, CD_NM)`` or a variant -- and store only
the code elsewhere: ``TB_STOCK.WH_CD = 'WH02'`` is 부산 물류센터 only by way of
``TB_COMM_CD`` row ``('WH', 'WH02', '부산 물류센터')``. Nothing declares that
link, so a question about 부산 물류센터 has nothing to match and the model
guesses a code.

At ingest (Korean mode only) this module finds such tables, reads their rows,
and for every code-like column whose distinct values all belong to exactly one
group appends the decoding to the column's description::

    창고코드 — 공통코드 WH: WH01=이천 물류센터, WH02=부산 물류센터
    (tb_comm_cd.grp_cd = 'WH')

The ``" — "`` separator is the one descriptions already use for appended
context, so label extraction keeps reading only ``창고코드``.

A column is left alone whenever the group is not certain: values outside every
group, or several groups that fit equally well (``01``/``02`` codes occur in
almost every group). A group of one name in several schemas is read from the
column's own schema. A code with several names, as in a table with a row per
language, takes the one name in Korean; with none or several, a column holding
that code is left alone too. A wrong decoding is worse than none.

Ingest keeps a description that is already stored, so the decoding lands on a
column's first ingest; a catalog ingested earlier needs its data layer reset
to pick it up. For the same reason a column that has a stored description is
not looked up again: its decoding would be thrown away, and each lookup is a
``SELECT DISTINCT`` over a table of the customer's database.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection
from typing import TYPE_CHECKING, Any

import pandas as pd

from auto_ontology.utils.sql_identifiers import qualified_name, quoted_identifier
from auto_ontology.utils.sql_limits import with_row_limit

if TYPE_CHECKING:
    from auto_ontology.connectors.base import SQLDatabase

logger = logging.getLogger(__name__)

#: ``(schema, table, group)`` of one group in a code table.
GroupKey = tuple[str, str, str]
#: ``{code: name}``, with ``None`` for a code whose name is not certain.
Codes = dict[str, str | None]

SEPARATOR = " — "
MARKER = "공통코드 "


def has_code_annotation(description: str | None) -> bool:
    """Whether *description* carries a decoded 공통코드 note from this module."""
    return SEPARATOR + MARKER in (description or "")


# Column roles of a shared code table, by name or by comment label.
_GROUP_NAMES = re.compile(
    r"^(?:grp_?cd|grp_?code|group_?cd|group_?code|cd_?grp(?:_?id)?|code_?grp|"
    r"code_?group|comm_?grp_?cd|cmm_?grp_?cd|com_?grp_?cd|upr_?cd|"
    r"코드그룹|그룹코드|코드그룹id)$"
)
_CODE_NAMES = re.compile(
    r"^(?:cd|code|comm_?cd|cmm_?cd|com_?cd|dtl_?cd|cd_?val|code_?value|"
    r"코드|상세코드|코드값)$"
)
_NAME_NAMES = re.compile(
    r"^(?:cd_?nm|code_?nm|cd_?name|code_?name|comm_?cd_?nm|cmm_?cd_?nm|"
    r"com_?cd_?nm|dtl_?cd_?nm|코드명|상세코드명|코드이름)$"
)
_LABEL_ALIASES = {
    "코드그룹": "group",
    "그룹코드": "group",
    "코드": "code",
    "코드명": "name",
}

# A column whose name or comment says it holds a code.
_CODE_COLUMN_NAME = re.compile(
    r"(?:_cd|_code|_gb|_gbn|_tp|_type|_stat|_sts|_div|_cls)$"
)
_CODE_COLUMN_LABEL = re.compile(r"(?:코드|구분|유형|상태|종류)")
_HANGUL = re.compile(r"[가-힣]")
_TEXT_TYPES = ("char", "text", "string", "varchar")

# More distinct values than this is not a code list.
_MAX_DISTINCT = 50
# Codes shown in a description; the rest are summarized.
_MAX_SHOWN = 20
# Rows read from a code table.
_MAX_CODE_ROWS = 5000
# Name tokens too generic to tie a column to a group.
_GENERIC_TOKENS = {
    "cd",
    "code",
    "gb",
    "gbn",
    "tp",
    "type",
    "stat",
    "sts",
    "div",
    "cls",
    "no",
}


def _label(description: Any) -> str:
    if not isinstance(description, str):
        return ""
    head = description.split(SEPARATOR, 1)[0]
    return re.sub(r"\s+", "", re.sub(r"\([^)]*\)", "", head))


def _role(name: str, description: Any) -> str | None:
    lowered = name.lower()
    if _GROUP_NAMES.fullmatch(lowered):
        return "group"
    if _NAME_NAMES.fullmatch(lowered):
        return "name"
    if _CODE_NAMES.fullmatch(lowered):
        return "code"
    return _LABEL_ALIASES.get(_label(description))


def find_code_tables(columns: pd.DataFrame) -> list[dict[str, str]]:
    """Tables with a group, a code and a code-name column, with those names."""
    found: list[dict[str, str]] = []
    if columns is None or columns.empty:
        return found
    for (schema, table), cols in columns.groupby(
        ["table_schema", "table_name"], observed=True
    ):
        roles: dict[str, str] = {}
        for row in cols.itertuples(index=False):
            role = _role(str(row.column_name), getattr(row, "description", None))
            if role and role not in roles:
                roles[role] = str(row.column_name)
        if {"group", "code", "name"} <= roles.keys():
            found.append({"schema": str(schema), "table": str(table), **roles})
    return found


def _certain_name(names: set[str]) -> str | None:
    """The one name, or the one in Korean, or ``None`` when that is unclear."""
    if len(names) > 1:
        names = {name for name in names if _HANGUL.search(name)}
    return next(iter(names)) if len(names) == 1 else None


def read_code_groups(
    connector: SQLDatabase, code_tables: list[dict[str, str]]
) -> dict[GroupKey, Codes]:
    """Every group of every code table found, with its codes."""
    names: dict[GroupKey, dict[str, set[str]]] = {}
    dialect = connector.dialect
    for spec in code_tables:
        sql = (
            f"SELECT {quoted_identifier(spec['group'], dialect)} AS g, "
            f"{quoted_identifier(spec['code'], dialect)} AS c, "
            f"{quoted_identifier(spec['name'], dialect)} AS n "
            f"FROM {qualified_name(spec['schema'], spec['table'], dialect=dialect)}"
        )
        try:
            rows = connector.execute(with_row_limit(sql, _MAX_CODE_ROWS, dialect))
        except Exception:  # noqa: BLE001 — decoding is best-effort
            logger.warning("공통코드: could not read %s", spec["table"], exc_info=True)
            continue
        # By position: Oracle returns the aliases in upper case.
        for group, code, name in rows.itertuples(index=False, name=None):
            if group is None or code is None or name is None:
                continue
            key = (spec["schema"], spec["table"], str(group).strip())
            codes = names.setdefault(key, {})
            codes.setdefault(str(code).strip(), set()).add(str(name).strip())
    return {
        key: {code: _certain_name(found) for code, found in codes.items()}
        for key, codes in names.items()
    }


def _tokens(text: str) -> set[str]:
    return {t for t in re.split(r"[\W_]+", text.lower()) if t} - _GENERIC_TOKENS


def choose_group(
    column_name: str,
    values: set[str],
    groups: dict[GroupKey, Codes],
    schema: str,
) -> GroupKey | None:
    """The one group that holds every value, or ``None`` when that is unclear.

    Among several, a group the column is named after is chosen. When the groups
    left all have one name, the one in *schema*, the column's own, is.
    """
    if not values:
        return None
    covering = [key for key, codes in groups.items() if values <= codes.keys()]
    if len(covering) > 1:
        wanted = _tokens(column_name)
        covering = [key for key in covering if _tokens(key[2]) & wanted] or covering
        if len({group for _, _, group in covering}) == 1:
            covering = [key for key in covering if key[0] == schema] or covering
    return covering[0] if len(covering) == 1 else None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _key(row: pd.Series) -> tuple[str, str, str]:
    return str(row["table_schema"]), str(row["table_name"]), str(row["column_name"])


def _is_code_column(name: str, data_type: Any, description: Any) -> bool:
    if not any(t in str(data_type or "").lower() for t in _TEXT_TYPES):
        return False
    return bool(
        _CODE_COLUMN_NAME.search(name.lower())
        or _CODE_COLUMN_LABEL.search(_label(description))
    )


def _distinct_values(
    connector: SQLDatabase, schema: str, table: str, column: str
) -> set[str] | None:
    """The column's values, or ``None`` when they are no code list."""
    dialect = connector.dialect
    col = quoted_identifier(column, dialect)
    sql = (
        f"SELECT DISTINCT {col} AS v "
        f"FROM {qualified_name(schema, table, dialect=dialect)} "
        f"WHERE {col} IS NOT NULL"
    )
    try:
        frame = connector.execute(with_row_limit(sql, _MAX_DISTINCT + 1, dialect))
    except Exception:  # noqa: BLE001 — decoding is best-effort
        logger.debug("공통코드: could not sample %s.%s", table, column, exc_info=True)
        return None
    values = {str(v).strip() for v in frame.iloc[:, 0].tolist() if str(v).strip()}
    return values if 0 < len(values) <= _MAX_DISTINCT else None


def describe(group: GroupKey, codes: Codes, group_column: str) -> str:
    """``공통코드 WH: WH01=이천 물류센터, … (tb_comm_cd.grp_cd = 'WH')``."""
    _, table, name = group
    named = {code: label for code, label in codes.items() if label is not None}
    shown = sorted(named.items())[:_MAX_SHOWN]
    pairs = ", ".join(f"{code}={label}" for code, label in shown)
    more = f" 외 {len(named) - len(shown)}개" if len(named) > len(shown) else ""
    return f"{MARKER}{name}: {pairs}{more} ({table}.{group_column} = '{name}')"


def annotate_common_codes(
    connector: SQLDatabase,
    columns: pd.DataFrame,
    described: Collection[tuple[str, str, str]] = frozenset(),
) -> pd.DataFrame:
    """*columns* with 공통코드 decodings appended to code columns' descriptions.

    *described* names the columns, as ``(schema, table, column)``, whose stored
    description this ingest will keep; they are left as they are.
    """
    code_tables = find_code_tables(columns)
    if not code_tables:
        return columns
    group_column = {
        (spec["schema"], spec["table"]): spec["group"] for spec in code_tables
    }
    wanted = [
        position
        for position, (_, row) in enumerate(columns.iterrows())
        if (str(row["table_schema"]), str(row["table_name"])) not in group_column
        and SEPARATOR + MARKER not in (_text(row.get("description")) or "")
        and _is_code_column(
            str(row["column_name"]), row.get("data_type"), _text(row.get("description"))
        )
        and _key(row) not in described
    ]
    if not wanted:
        return columns
    groups = read_code_groups(connector, code_tables)
    if not groups:
        return columns

    out = columns.copy()
    if "description" not in out.columns:
        out["description"] = pd.NA
    out["description"] = out["description"].astype("object")
    decoded = 0
    description_at = out.columns.get_loc("description")
    for position in wanted:
        row = out.iloc[position]
        schema, table, column = _key(row)
        description = _text(row["description"])
        values = _distinct_values(connector, schema, table, column)
        if values is None:
            continue
        group = choose_group(column, values, groups, schema)
        if group is None or any(groups[group][value] is None for value in values):
            continue
        note = describe(group, groups[group], group_column[group[:2]])
        out.iat[position, description_at] = (
            f"{description}{SEPARATOR}{note}" if description else note
        )
        decoded += 1
    if decoded:
        logger.info("공통코드: decoded %d code column(s)", decoded)
    return out


__all__ = [
    "annotate_common_codes",
    "choose_group",
    "describe",
    "find_code_tables",
    "read_code_groups",
]
