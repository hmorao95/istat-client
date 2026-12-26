"""This module tests :mod:`istat.cli`: the Fire commands, main() and cli()."""

from __future__ import annotations  # For postponed evaluation of annotations

import logging  # For the istat logger's handlers
import sys  # For patching argv and the standard streams
from pathlib import Path  # For the tmp_path type hints
from typing import TYPE_CHECKING, Any  # For checker-only imports and Any

import fire  # For running commands through Fire
import pandas as pd  # For reading and building frames
import pytest  # For fixtures and raises checks

from istat import Istat, parsing  # For the client type and Availability
from istat import cli as cli_module  # For the CLI module under test
from tests.fakes import FLOW, KEY, REF, FakeIstat, load  # For the fakes and fixtures

if TYPE_CHECKING:
    from collections.abc import Iterator  # For the fixture's generator type hint


@pytest.fixture(autouse=True)
def _close_cli_log_handlers() -> Iterator[None]:
    """This function removes the handlers a CLI run attached, so no log file stays open."""
    yield
    logger = logging.getLogger("istat")
    for handler in list(logger.handlers):
        if getattr(handler, cli_module._CLI_HANDLER_FLAG, False):
            logger.removeHandler(handler)
            handler.close()
    logger.setLevel(logging.NOTSET)


@pytest.fixture
def cli(client: Istat, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """This function returns the CLI class, building the fake-backed client, run from ``tmp_path``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli_module, "Istat", lambda: client)
    return cli_module._Cli


def test_cli_browsing(cli: Any) -> None:
    """This function checks the dataflows, dimensions, codes, keys and availability commands."""
    assert "Coltivazioni" in fire.Fire(cli, command=["dataflows"])
    assert "151_884" in fire.Fire(
        cli, command=["dataflows", "--search", "disoccupazione"]
    )
    assert "CL_ITTER107" in fire.Fire(cli, command=["dimensions", FLOW])
    assert "seasonally adjusted" in fire.Fire(
        cli, command=["codes", FLOW, "adjustment"]
    )
    assert "Y50-74" in fire.Fire(
        cli, command=["codes", FLOW, "age", "--search", "74", "--key", "M.IT....."]
    )
    key = fire.Fire(cli, command=["build-key", FLOW, "--dims", "sex=1+2;age=Y15-74"])
    assert key == "....1+2.Y15-74."
    text = fire.Fire(cli, command=["availability", FLOW])
    assert "last updated  2026-12-02T09:04:36.729000+00:00" in text
    assert "observations  289100" in text
    assert "periods       2004-01-01 to 2026-10-31" in text
    assert "AGE           8 codes" in text
    assert fire.Fire(cli, command=["last-updated", FLOW]) == (
        "2026-12-02T09:04:36.729000+00:00"
    )


def test_cli_availability_text_without_values() -> None:
    """This function checks that missing fields print as dashes and long code lists are cut."""
    avail = parsing.Availability(
        flow="A,B", updated=None, observations=None, series=None, start=None,
        end=None, codes={"X": tuple(f"C{i}" for i in range(15))},
    )  # fmt: skip
    text = cli_module._availability_text(avail)
    assert "last updated  -" in text
    assert "periods       - to -" in text
    assert text.endswith("C11 ...")


def test_cli_last_updated_unknown(cli: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that a dataflow without LAST_UPDATE prints 'unknown'."""
    text = load("dataflow_151_874.xml").replace('id="LAST_UPDATE"', 'id="OTHER"')
    monkeypatch.setattr(Istat, "_request", lambda *a, **k: text)
    monkeypatch.setattr(cli_module, "Istat", Istat)
    assert fire.Fire(cli_module._Cli, command=["last-updated", FLOW]) == "unknown"


def test_cli_data(cli: Any, tmp_path: Path, fake: FakeIstat) -> None:
    """This function checks the data command in each shape, printed or written."""
    text = fire.Fire(cli, command=["data", FLOW, KEY, "--start", "2026-09"])
    assert "obs_value" in text
    assert "note_ds" not in text  # only the main columns are printed
    assert fake.data_calls()[-1][1]["startPeriod"] == "2026-09"
    assert "edition" in fire.Fire(cli, command=["data", FLOW, KEY, "--tidy"])
    wide = fire.Fire(cli, command=["data", FLOW, KEY, "--wide"])
    assert "M.IT.UNEM_R.Y.9.Y15-74.2026M12G2" in wide
    fire.Fire(
        cli,
        command=["data", FLOW, "--dims", "freq=M;ref_area=IT;data_type=UNEM_R;adjustment=Y;sex=9",
                 "--last-n", "1", "--labels"],
    )  # fmt: skip
    assert fake.data_calls()[-1][:2] == (
        f"data/{REF}/{KEY}",
        {"lastNObservations": "1"},
    )
    status = fire.Fire(cli, command=["data", FLOW, KEY, "--out", "u.csv"])
    assert status.endswith(f"-> {Path('outputs') / 'u.csv'}")
    assert len(pd.read_csv(tmp_path / "outputs" / "u.csv")) == 48
    assert fire.Fire(cli, command=["data", FLOW, "X.X.X.X.X.X.X"]) == "No observations."


def test_cli_update_csv(cli: Any, fake: FakeIstat) -> None:
    """This function checks that update-csv creates the file, then reports nothing new."""
    command = ["update-csv", "u.csv", FLOW, KEY, "--start", "2026-08", "--tidy"]
    assert fire.Fire(cli, command=command) == (
        f"Wrote 48 new/revised rows -> {Path('outputs') / 'u.csv'}"
    )
    again = ["update-csv", "u.csv", FLOW, KEY, "--lookback-days", "31", "--tidy"]
    assert fire.Fire(cli, command=again).startswith("Wrote 0 new/revised rows")
    assert fake.data_calls()[-1][1] == {"startPeriod": "2026-07-01"}


def test_cli_writes_dataflows(cli: Any, tmp_path: Path) -> None:
    """This function checks that --out writes the listing."""
    fire.Fire(cli, command=["dataflows", "--out", "flows.csv"])
    assert len(pd.read_csv(tmp_path / "outputs" / "flows.csv")) == 6


def test_dims_parsing() -> None:
    """This function checks the parsing of the --dims argument."""
    assert cli_module._dims(None) is None
    assert cli_module._dims("SEX=1+2; age = Y15-74;;") == {
        "SEX": "1+2",
        "age": "Y15-74",
    }
    with pytest.raises(ValueError, match="DIMENSION=CODE pairs"):
        cli_module._dims("SEX")


@pytest.mark.parametrize("dims", ["SEX=1;SEX=2", "SEX=1; sex = 2", "SEX=1;AGE=;sEx=2"])
def test_dims_name_given_twice(
    cli: Any, fake: FakeIstat, capsys: pytest.CaptureFixture[str], dims: str
) -> None:
    """This function checks that a repeated name is refused, with the form for several codes."""
    with pytest.raises(SystemExit) as excinfo:
        cli_module.main(["data", FLOW, "--dims", dims])
    assert excinfo.value.code == 1
    message = capsys.readouterr().err
    assert "Error: --dims names " in message
    assert "twice; join the codes with '+': " in message
    assert "=1+2" in message
    assert not fake.calls


def test_main_turns_errors_into_exit_code(
    cli: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """This function checks that an expected error prints one line and exits 1."""
    with pytest.raises(SystemExit) as excinfo:
        cli_module.main(["data", FLOW, KEY, "--start", "June"])
    assert excinfo.value.code == 1
    assert "Error: start='June' is not a period" in capsys.readouterr().err


def test_main_runs_and_logs_to_file(cli: Any, tmp_path: Path) -> None:
    """This function checks that the log file collects the fetch summary; main returns None."""
    command = ["data", FLOW, KEY, "--log-file", "run.log", "--log-level", "info"]
    cli_module.main(command)
    log = (tmp_path / "outputs" / "run.log").read_text("utf-8")
    assert f"{FLOW}/{KEY}: fetched 48 rows" in log


def test_console_script_returns_none(
    cli: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """This function checks that the console-script target prints once and returns None (exit 0)."""
    monkeypatch.setattr(sys, "argv", ["istat", "build-key", FLOW, "--dims", "sex=9"])
    cli_module.cli()
    assert capsys.readouterr().out.strip() == "....9.."


def test_utf8_pipes(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that redirected streams are switched to UTF-8; a console is left alone."""

    class Stream:
        """This class is a stand-in for a text stream."""

        def __init__(self, *, tty: bool) -> None:
            self.tty = tty
            self.encoding = "cp1252"

        def isatty(self) -> bool:
            return self.tty

        def reconfigure(self, encoding: str) -> None:
            self.encoding = encoding

    piped, console = Stream(tty=False), Stream(tty=True)
    monkeypatch.setattr("istat.cli.io.TextIOWrapper", Stream)
    monkeypatch.setattr(sys, "__stdout__", piped)
    monkeypatch.setattr(sys, "__stderr__", console)
    cli_module._utf8_pipes()
    assert piped.encoding == "utf-8"
    assert console.encoding == "cp1252"


def test_main_columns() -> None:
    """This function checks the printed columns of the long shape."""
    frame = pd.DataFrame(
        columns=["key", "sex", "time_period", "date", "obs_value", "unit_meas"]
    )
    assert cli_module._main_columns(frame) == [
        "key",
        "time_period",
        "obs_value",
        "unit_meas",
    ]
