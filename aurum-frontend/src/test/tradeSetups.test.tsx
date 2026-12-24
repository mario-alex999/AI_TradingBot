import { describe, expect, it } from 'vitest';
import { render } from '@testing-library/react';
import { CandlestickChart } from '@/components/charts/CandlestickChart';
import { buildTradeSetups, setupTitle, type TradeSetup } from '@/utils/tradeSetups';
import type { ApprovalRequest } from '@/types/approvals';
import type { ExecRequest } from '@/types/execution';
import { createdCharts } from './lightweightChartsMock';

const exec = (over: Partial<ExecRequest>): ExecRequest =>
  ({
    executionRequestId: 'e-1', kind: 'trade', status: 'PLACED', symbol: 'XAUUSD', action: 'SELL', requestedPrice: '3650.334',
    stopLoss: '3653.254', takeProfit: '3613.435', fillPrice: null, positionOpen: false, approvalId: 'ap-1',
    orderExpiresAt: '2026-12-24T22:22:00+00:00', ...over,
  }) as ExecRequest;
const approval = (over: Partial<ApprovalRequest>): ApprovalRequest =>
  ({ approvalId: 'ap-2', symbol: 'XAUUSD', direction: 'BUY', status: 'PENDING', entry: 3600, stopLoss: 3590, takeProfit: 3640,
     expiresAt: '2026-12-24T14:00:00+00:00', ...over }) as ApprovalRequest;

describe('limit order setups on the chart', () => {
  it('combines approvals waiting for a person with Module 09 limit orders, without duplicates', () => {
    const s = buildTradeSetups('XAUUSD', [approval({}), approval({ approvalId: 'ap-1', status: 'EXECUTION_PENDING' })], [exec({})]);
    expect(s.map((x) => [x.id, x.stage])).toEqual([['e-1', 'resting'], ['ap-2', 'awaiting']]);
    expect(setupTitle(s[0]!)).toBe('SELL LIMIT · waiting at the broker');
    expect(s[0]).toMatchObject({ entry: 3650.334, stopLoss: 3653.254, takeProfit: 3613.435 });
    expect(setupTitle(s[1]!)).toBe('BUY LIMIT · awaiting your approval');
  });

  it('leaves out other instruments, finished requests and closed positions; shows open fills at the fill price', () => {
    const s = buildTradeSetups(
      'XAUUSD',
      [approval({ status: 'REJECTED' }), approval({ approvalId: 'ap-3', symbol: 'EURUSD' })],
      [
        exec({ executionRequestId: 'c', status: 'CANCELLED' }),
        exec({ executionRequestId: 'x', status: 'FILLED', positionOpen: false }),
        exec({ executionRequestId: 'f', status: 'FILLED', positionOpen: true, fillPrice: '3650.30' }),
        exec({ executionRequestId: 'm', kind: 'management' }),
      ],
    );
    expect(s).toHaveLength(1);
    expect(s[0]).toMatchObject({ id: 'f', stage: 'filled', entry: 3650.3, expiresAt: null });
  });

  it('draws the entry, stop-loss and take-profit as price lines', () => {
    const setup: TradeSetup = { id: 'e-1', symbol: 'XAUUSD', direction: 'SELL', entry: 3650.334, stopLoss: 3653.254, takeProfit: 3613.435,
      stage: 'resting', label: 'waiting at the broker', expiresAt: null };
    render(<CandlestickChart candles={[{ time: 1, open: 1, high: 2, low: 0.5, close: 1.5, volume: 1 }]} digits={3} setups={[setup]} />);
    const lines = createdCharts.at(-1)!.priceLines as { price: number; title: string }[];
    expect(lines.map((l) => [l.price, l.title])).toEqual([
      [3650.334, 'SELL LIMIT · waiting at the broker'],
      [3653.254, 'SL'],
      [3613.435, 'TP'],
    ]);
  });
});
