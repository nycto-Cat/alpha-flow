"""Qlib binary dump helpers (adapted from microsoft/qlib scripts/dump_bin.py, MIT).

pyqlib 0.9.7 wheel omits scripts/dump_bin — we vendor DumpDataAll / DumpDataUpdate
and use ThreadPoolExecutor for Windows-friendly builds.
"""

from __future__ import annotations

import abc
import logging
import shutil
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import partial
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

try:
    from qlib.utils import code_to_fname, fname_to_code
except Exception:  # noqa: BLE001

    def fname_to_code(name: str) -> str:  # type: ignore[misc]
        return str(name).strip().lower()

    def code_to_fname(code: str) -> str:  # type: ignore[misc]
        return str(code).strip().lower()


def read_as_df(file_path: str | Path) -> pd.DataFrame:
    file_path = Path(file_path).expanduser()
    if not file_path.is_file():
        raise FileNotFoundError(str(file_path))
    suffix = file_path.suffix.lower()
    if suffix == ".csv":
        return pd.read_csv(file_path, low_memory=False)
    if suffix == ".parquet":
        return pd.read_parquet(file_path)
    raise ValueError(f"Unsupported file format: {suffix}")


class DumpDataBase:
    INSTRUMENTS_START_FIELD = "start_datetime"
    INSTRUMENTS_END_FIELD = "end_datetime"
    CALENDARS_DIR_NAME = "calendars"
    FEATURES_DIR_NAME = "features"
    INSTRUMENTS_DIR_NAME = "instruments"
    DUMP_FILE_SUFFIX = ".bin"
    DAILY_FORMAT = "%Y-%m-%d"
    INSTRUMENTS_SEP = "\t"
    INSTRUMENTS_FILE_NAME = "all.txt"
    UPDATE_MODE = "update"
    ALL_MODE = "all"

    def __init__(
        self,
        data_path: str,
        qlib_dir: str,
        backup_dir: str | None = None,
        freq: str = "day",
        max_workers: int = 8,
        date_field_name: str = "date",
        file_suffix: str = ".csv",
        symbol_field_name: str = "symbol",
        exclude_fields: str = "",
        include_fields: str = "",
        limit_nums: int | None = None,
    ) -> None:
        data_path_p = Path(data_path).expanduser()
        exclude = [x.strip() for x in str(exclude_fields).split(",") if x.strip()]
        include = [x.strip() for x in str(include_fields).split(",") if x.strip()]
        self._exclude_fields = tuple(exclude)
        self._include_fields = tuple(include)
        self.file_suffix = file_suffix
        self.symbol_field_name = symbol_field_name
        self.date_field_name = date_field_name
        if data_path_p.is_dir():
            self.df_files = sorted(
                p
                for p in data_path_p.glob(f"*{self.file_suffix}")
                if p.is_file() and ".tmp." not in p.name and not p.name.endswith(".part")
            )
        else:
            self.df_files = [data_path_p]
        if limit_nums is not None:
            self.df_files = self.df_files[: int(limit_nums)]
        self.qlib_dir = Path(qlib_dir).expanduser()
        self.backup_dir = None if backup_dir is None else Path(backup_dir).expanduser()
        if self.backup_dir is not None and self.qlib_dir.exists():
            if self.backup_dir.exists():
                shutil.rmtree(self.backup_dir)
            shutil.copytree(str(self.qlib_dir.resolve()), str(self.backup_dir.resolve()))

        self.freq = freq
        self.works = max(1, int(max_workers))
        self._calendars_dir = self.qlib_dir / self.CALENDARS_DIR_NAME
        self._features_dir = self.qlib_dir / self.FEATURES_DIR_NAME
        self._instruments_dir = self.qlib_dir / self.INSTRUMENTS_DIR_NAME
        self._calendars_list: list[pd.Timestamp] = []
        self._mode = self.ALL_MODE
        self._kwargs: dict[str, Any] = {}

    def _format_datetime(self, datetime_d: Any) -> str:
        return pd.Timestamp(datetime_d).strftime(self.DAILY_FORMAT)

    def _get_source_data(self, file_path: Path) -> pd.DataFrame:
        try:
            df = read_as_df(file_path)
        except FileNotFoundError:
            logger.warning("qlib dump skip missing file: %s", file_path)
            return pd.DataFrame()
        if self.date_field_name in df.columns:
            df[self.date_field_name] = pd.to_datetime(df[self.date_field_name])
        return df

    def get_symbol_from_file(self, file_path: Path) -> str:
        return fname_to_code(file_path.stem.strip().lower())

    def get_dump_fields(self, df_columns: Iterable[str]) -> Iterable[str]:
        if self._include_fields:
            return self._include_fields
        if self._exclude_fields:
            return [c for c in df_columns if c not in self._exclude_fields]
        return list(df_columns)

    @staticmethod
    def _read_calendars(calendar_path: Path) -> list[pd.Timestamp]:
        return sorted(
            map(pd.Timestamp, pd.read_csv(calendar_path, header=None).loc[:, 0].tolist())
        )

    def _read_instruments(self, instrument_path: Path) -> pd.DataFrame:
        return pd.read_csv(
            instrument_path,
            sep=self.INSTRUMENTS_SEP,
            names=[
                self.symbol_field_name,
                self.INSTRUMENTS_START_FIELD,
                self.INSTRUMENTS_END_FIELD,
            ],
        )

    def save_calendars(self, calendars_data: list) -> None:
        self._calendars_dir.mkdir(parents=True, exist_ok=True)
        path = self._calendars_dir / f"{self.freq}.txt"
        lines = [self._format_datetime(x) for x in calendars_data]
        np.savetxt(str(path), lines, fmt="%s", encoding="utf-8")

    def save_instruments(self, instruments_data: list | pd.DataFrame) -> None:
        self._instruments_dir.mkdir(parents=True, exist_ok=True)
        path = self._instruments_dir / self.INSTRUMENTS_FILE_NAME
        if isinstance(instruments_data, pd.DataFrame):
            fields = [
                self.symbol_field_name,
                self.INSTRUMENTS_START_FIELD,
                self.INSTRUMENTS_END_FIELD,
            ]
            df = instruments_data.loc[:, fields].copy()
            df[self.symbol_field_name] = df[self.symbol_field_name].apply(
                lambda x: fname_to_code(str(x).lower()).upper()
            )
            df.to_csv(path, header=False, sep=self.INSTRUMENTS_SEP, index=False)
        else:
            np.savetxt(str(path), instruments_data, fmt="%s", encoding="utf-8")

    def data_merge_calendar(
        self, df: pd.DataFrame, calendars_list: list[pd.Timestamp]
    ) -> pd.DataFrame:
        calendars_df = pd.DataFrame(data=calendars_list, columns=[self.date_field_name])
        calendars_df[self.date_field_name] = calendars_df[self.date_field_name].astype(
            "datetime64[ns]"
        )
        cal_df = calendars_df[
            (calendars_df[self.date_field_name] >= df[self.date_field_name].min())
            & (calendars_df[self.date_field_name] <= df[self.date_field_name].max())
        ]
        cal_df = cal_df.set_index(self.date_field_name)
        work = df.set_index(self.date_field_name)
        return work.reindex(cal_df.index)

    @staticmethod
    def get_datetime_index(df: pd.DataFrame, calendar_list: list[pd.Timestamp]) -> int:
        return calendar_list.index(df.index.min())

    def _get_date(
        self,
        file_or_df: Path | pd.DataFrame,
        *,
        is_begin_end: bool = False,
        as_set: bool = False,
    ) -> Any:
        df = file_or_df if isinstance(file_or_df, pd.DataFrame) else self._get_source_data(file_or_df)
        if df.empty or self.date_field_name not in df.columns:
            calendars = pd.Series(dtype="float64")
        else:
            calendars = df[self.date_field_name]
        if is_begin_end and as_set:
            return (calendars.min(), calendars.max()), set(calendars)
        if is_begin_end:
            return calendars.min(), calendars.max()
        if as_set:
            return set(calendars)
        return calendars.tolist()

    def _data_to_bin(
        self, df: pd.DataFrame, calendar_list: list[pd.Timestamp], features_dir: Path
    ) -> None:
        if df.empty or not calendar_list:
            return
        aligned = self.data_merge_calendar(df, calendar_list)
        if aligned.empty:
            return
        date_index = self.get_datetime_index(aligned, calendar_list)
        for field in self.get_dump_fields(aligned.columns):
            if field not in aligned.columns:
                continue
            bin_path = features_dir / f"{str(field).lower()}.{self.freq}{self.DUMP_FILE_SUFFIX}"
            values = np.asarray(aligned[field], dtype="<f")
            if bin_path.exists() and self._mode == self.UPDATE_MODE:
                with bin_path.open("ab") as fp:
                    values.tofile(fp)
            else:
                np.hstack([np.array([date_index], dtype="<f"), values]).astype("<f").tofile(
                    str(bin_path.resolve())
                )

    def _dump_bin(
        self, file_or_data: Path | pd.DataFrame, calendar_list: list[pd.Timestamp]
    ) -> None:
        if not calendar_list:
            return
        if isinstance(file_or_data, pd.DataFrame):
            if file_or_data.empty:
                return
            code = fname_to_code(str(file_or_data.iloc[0][self.symbol_field_name]).lower())
            df = file_or_data
        elif isinstance(file_or_data, Path):
            code = self.get_symbol_from_file(file_or_data)
            df = self._get_source_data(file_or_data)
        else:
            raise ValueError(f"unsupported {type(file_or_data)}")
        if df is None or df.empty:
            return
        df = df.drop_duplicates(self.date_field_name)
        features_dir = self._features_dir / code_to_fname(code).lower()
        features_dir.mkdir(parents=True, exist_ok=True)
        self._data_to_bin(df, calendar_list, features_dir)

    @abc.abstractmethod
    def dump(self) -> None:
        raise NotImplementedError

    def __call__(self, *args: Any, **kwargs: Any) -> None:
        self.dump()


class DumpDataAll(DumpDataBase):
    def _get_all_date(self) -> None:
        all_datetime: set[pd.Timestamp] = set()
        date_range_list: list[str] = []
        for file_path in self.df_files:
            try:
                (begin_t, end_t), calendars = self._get_date(
                    file_path, as_set=True, is_begin_end=True
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("skip %s: %s", file_path.name, exc)
                continue
            all_datetime |= set(calendars)
            if isinstance(begin_t, pd.Timestamp) and isinstance(end_t, pd.Timestamp):
                symbol = self.get_symbol_from_file(file_path).upper()
                date_range_list.append(
                    self.INSTRUMENTS_SEP.join(
                        [symbol, self._format_datetime(begin_t), self._format_datetime(end_t)]
                    )
                )
        self._kwargs["all_datetime_set"] = all_datetime
        self._kwargs["date_range_list"] = date_range_list

    def dump(self) -> None:
        self._get_all_date()
        self._calendars_list = sorted(map(pd.Timestamp, self._kwargs["all_datetime_set"]))
        self.save_calendars(self._calendars_list)
        self.save_instruments(self._kwargs["date_range_list"])
        dump_one = partial(self._dump_bin, calendar_list=self._calendars_list)
        with ThreadPoolExecutor(max_workers=self.works) as pool:
            list(pool.map(dump_one, self.df_files))


class DumpDataUpdate(DumpDataBase):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._mode = self.UPDATE_MODE
        cal_path = self._calendars_dir / f"{self.freq}.txt"
        if not cal_path.is_file():
            raise FileNotFoundError(f"missing calendar for update: {cal_path}")
        self._old_calendar_list = self._read_calendars(cal_path)
        inst_path = self._instruments_dir / self.INSTRUMENTS_FILE_NAME
        self._update_instruments = (
            self._read_instruments(inst_path)
            .set_index([self.symbol_field_name])
            .to_dict(orient="index")
        )
        self._all_data = self._load_all_source_data()
        last_cal = self._old_calendar_list[-1] if self._old_calendar_list else pd.Timestamp("1970-01-01")
        new_dates = sorted(
            x
            for x in self._all_data[self.date_field_name].unique()
            if pd.Timestamp(x) > last_cal
        )
        self._new_calendar_list = list(self._old_calendar_list) + list(new_dates)

    def _load_all_source_data(self) -> pd.DataFrame:
        frames: list[pd.DataFrame] = []

        def _read(path: Path) -> pd.DataFrame | None:
            try:
                df = read_as_df(path)
            except FileNotFoundError:
                logger.warning("qlib dump skip missing file: %s", path)
                return None
            if self.date_field_name in df.columns:
                df[self.date_field_name] = pd.to_datetime(df[self.date_field_name])
            if self.symbol_field_name not in df.columns:
                df[self.symbol_field_name] = self.get_symbol_from_file(path)
            return df

        with ThreadPoolExecutor(max_workers=self.works) as pool:
            for df in pool.map(_read, self.df_files):
                if df is not None and not df.empty:
                    frames.append(df)
        if not frames:
            return pd.DataFrame(columns=[self.date_field_name, self.symbol_field_name])
        return pd.concat(frames, sort=False, ignore_index=True)

    def dump(self) -> None:
        self.save_calendars(self._new_calendar_list)
        errors: dict[str, str] = {}
        futures = {}
        with ThreadPoolExecutor(max_workers=self.works) as pool:
            for code, df in self._all_data.groupby(self.symbol_field_name, group_keys=False):
                code_u = fname_to_code(str(code).lower()).upper()
                start_t, end_t = self._get_date(df, is_begin_end=True)
                if not (isinstance(start_t, pd.Timestamp) and isinstance(end_t, pd.Timestamp)):
                    continue
                if code_u in self._update_instruments:
                    end_old = pd.Timestamp(
                        self._update_instruments[code_u][self.INSTRUMENTS_END_FIELD]
                    )
                    upd = df[df[self.date_field_name] > end_old].sort_values(self.date_field_name)
                    if upd.empty:
                        continue
                    self._update_instruments[code_u][self.INSTRUMENTS_END_FIELD] = (
                        self._format_datetime(end_t)
                    )
                    futures[pool.submit(self._dump_bin, upd, upd[self.date_field_name].tolist())] = (
                        code_u
                    )
                else:
                    # IPO: keep delisted; add new listings
                    self._update_instruments[code_u] = {
                        self.INSTRUMENTS_START_FIELD: self._format_datetime(start_t),
                        self.INSTRUMENTS_END_FIELD: self._format_datetime(end_t),
                    }
                    futures[
                        pool.submit(self._dump_bin, df, self._new_calendar_list)
                    ] = code_u

            for fut in as_completed(futures):
                try:
                    fut.result()
                except Exception:  # noqa: BLE001
                    errors[futures[fut]] = traceback.format_exc()
        if errors:
            logger.warning("DumpDataUpdate errors (%d): %s", len(errors), list(errors)[:5])
        inst_df = pd.DataFrame.from_dict(self._update_instruments, orient="index")
        inst_df.index.names = [self.symbol_field_name]
        self.save_instruments(inst_df.reset_index())
