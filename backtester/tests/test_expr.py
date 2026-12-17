"""Expressions in the app's conditions (roadmap 14f): bt/spec.py validation and backtestengine/expr.py evaluation.
The browser's twin (static/js/expr.js) is compared trade by trade in tests/parity. Run in the backtester image:
  docker run --rm --network none -v $PWD:/b -w /b --entrypoint python charting-engine-backtester -m unittest discover tests
"""
import unittest

import numpy as np

from backtestengine import expr
from bt import spec


class Cols:
    def __init__(self, cols):
        self.__dict__.update({k: np.asarray(v, float) for k, v in cols.items()})
        self.n = len(next(iter(cols.values())))

    def __len__(self):
        return self.n


class FakeFrame:
    """Prices only: what _Eval reads (frame.c, frame.series)."""

    def __init__(self, cols):
        self.c = Cols(cols)

    def series(self, o):
        return getattr(self.c, o['px'])


def run(text, want='number', **cols):
    return expr.evaluate(expr.app_expr(text, '1h', want), FakeFrame(cols))


class TestParse(unittest.TestCase):
    def ok(self, text, want='number'):
        return expr.app_expr(text, '1h', want)

    def bad(self, text, want='number', has=''):
        with self.assertRaises(expr.UnsupportedExpression) as e:
            expr.app_expr(text, '1h', want)
        self.assertIn(has, str(e.exception))

    def test_forms(self):
        self.assertEqual(self.ok('sma(50) * 1.02').operands, [{'ind': 'sma', 'p': [50], 'f': None, 'tf': None}])
        self.assertEqual(self.ok('macd.signal(12, 26, 9)').operands, self.ok('macd_signal(12, 26, 9)').operands)
        self.assertEqual(self.ok('candle.rsi(14) < 30', 'condition').operands, self.ok('rsi(14) < 30', 'condition').operands)
        self.assertEqual(self.ok('rsi_4h(14)').operands[0]['tf'], '4h')
        self.assertEqual(self.ok('rsi_1h(14)').operands[0]['tf'], None)        # the strategy's own timeframe
        self.assertEqual(self.ok('ema_1D(20)').operands[0]['tf'], '1d')
        self.assertTrue(self.ok('crossover(close, sma(20))', 'condition').is_cond)
        self.assertTrue(self.ok('rsi(14) > 50 ? close > open : close < open', 'condition').is_cond)
        self.assertFalse(self.ok('rsi(14) > 50 ? 1 : -1').is_cond)

    def test_rejected(self):
        self.bad('rsi(14) < 30', 'number', 'is a condition')
        self.bad('sma(20) * 2', 'condition', 'is a number')
        self.bad('foo(3)', has='unknown indicator')
        self.bad('bb(20, 2)', has='needs a field')
        self.bad('close[-1]', has='[n]')
        self.bad('sma(0)', has='1 .. 1000')
        self.bad('rsi_15m(14)', has='higher')
        self.bad('Math.pow(2)', has='takes 2')
        self.bad('Math.random()', has='not available')
        self.bad('close.constructor', has='unsupported reference')
        self.bad("constructor.constructor('x')()", has='unsupported')
        self.bad('entry.close > 0', 'condition', 'only defined in exits')
        self.bad('x' * 401, has='longer than')
        self.bad('', has='empty')
        self.bad(' + '.join(['close'] * 13), has='more than 12')


class TestEvaluate(unittest.TestCase):
    def test_arithmetic(self):
        v = run('close * 2 - high[1]', close=[10, 11, 12], high=[11, 12, 13])
        self.assertTrue(np.isnan(v[0]))
        self.assertEqual(list(v[1:]), [11.0, 12.0])
        self.assertEqual(list(run('Math.max(close, 11.5) % 5', close=[10, 11, 12])), [1.5, 1.5, 2.0])
        self.assertEqual(list(run('close > 10 ? 1 : -1', close=[10, 11])), [-1.0, 1.0])

    def test_condition(self):
        v = run('close > high[1] || Math.max(close, 12) == 12', 'condition', close=[10, 11, 12, 13, 14], high=[11, 12, 13, 14, 15])
        self.assertEqual(list(v), [True, True, True, False, False])
        v = run('crossover(close, 11)', 'condition', close=[10, 12, 10, 12])
        self.assertEqual(list(v), [False, True, False, True])

    def test_nan_is_false(self):
        self.assertEqual(list(run('close[5] > 0', 'condition', close=[1, 2])), [False, False])


class TestSpec(unittest.TestCase):
    def test_strategy(self):
        st = spec.strategy({'tf': '1h', 'long': {'entry': [
            {'a': {'px': 'close'}, 'op': '>', 'b': {'x': ' sma(50) * 1.02 '}},
            {'expr': 'rsi(14) < 70', 'join': 'or'},
            {'group': [{'expr': 'close > ema_4h(50)'}]}], 'stop': {'k': 'pct', 'v': 0.02}}})
        e = st['long']['entry']
        self.assertEqual(e[0]['b'], {'x': 'sma(50) * 1.02'})
        self.assertEqual(e[1], {'expr': 'rsi(14) < 70', 'join': 'or'})

    def test_errors_name_the_expression(self):
        with self.assertRaises(spec.SpecError) as e:
            spec.conds([{'expr': 'rsi(14) +'}], tf_engine='1h')
        self.assertIn('expression:', str(e.exception))
        with self.assertRaises(spec.SpecError):
            spec.conds([{'expr': 'rsi_15m(14) < 30'}], tf_engine='1h')     # lower than the screen's timeframe
        with self.assertRaises(spec.SpecError):
            spec.columns([{'x': 'rsi(14) < 30'}], '1h')                     # a column is a number

    def test_meta(self):
        m = spec.meta()['expressions']
        self.assertEqual(m['max_length'], expr.MAX_TEXT)
        self.assertIn('max', m['math'])


if __name__ == '__main__':
    unittest.main()
