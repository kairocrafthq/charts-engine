"""Python backtest engine: numpy / numba, rule-for-rule equal to the app's JavaScript engine."""
from .runner import run, run_many, workers
from .strategy import Frame, from_engine, to_engine
