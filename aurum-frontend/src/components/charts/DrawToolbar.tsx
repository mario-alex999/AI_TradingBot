import { useState } from 'react';
import type { LucideIcon } from 'lucide-react';
import {
  AlignVerticalSpaceAround,
  ArrowUpRight,
  Brush,
  Circle,
  Eye,
  EyeOff,
  Lock,
  LockOpen,
  Magnet,
  Minus,
  MousePointer2,
  MoveDiagonal2,
  MoveRight,
  MoveUpRight,
  Repeat2,
  Rows3,
  Ruler,
  Scale,
  SeparatorVertical,
  Slash,
  Square,
  Trash2,
  Type,
  Undo2,
} from 'lucide-react';
import { ConfirmDialog } from '@/components/common/ConfirmDialog';
import { useDrawingStore } from '@/stores/drawingStore';
import { cn } from '@/utils/cn';
import { DRAWING_COLORS, type Drawing, type DrawingStyle, type ToolId } from './drawings/types';

type Icon = LucideIcon;

const DRAW_TOOLS: { group: string; tools: { id: ToolId; label: string; icon: Icon; keys?: string }[] }[] = [
  { group: 'Pointer', tools: [{ id: 'cursor', label: 'Cursor (select and move drawings)', icon: MousePointer2, keys: 'Esc' }] },
  {
    group: 'Lines',
    tools: [
      { id: 'trend', label: 'Trend line', icon: Slash, keys: 'Alt+T' },
      { id: 'ray', label: 'Ray', icon: MoveUpRight },
      { id: 'extended', label: 'Extended line', icon: MoveDiagonal2 },
      { id: 'hline', label: 'Horizontal line', icon: Minus, keys: 'Alt+H' },
      { id: 'hray', label: 'Horizontal ray', icon: MoveRight, keys: 'Alt+J' },
      { id: 'vline', label: 'Vertical line', icon: SeparatorVertical, keys: 'Alt+V' },
      { id: 'channel', label: 'Parallel channel', icon: Rows3, keys: 'Alt+C' },
      { id: 'arrow', label: 'Arrow', icon: ArrowUpRight },
    ],
  },
  {
    group: 'Shapes',
    tools: [
      { id: 'rect', label: 'Rectangle', icon: Square, keys: 'Alt+R' },
      { id: 'ellipse', label: 'Ellipse', icon: Circle },
      { id: 'brush', label: 'Brush', icon: Brush, keys: 'Alt+B' },
      { id: 'text', label: 'Text note', icon: Type, keys: 'Alt+N' },
    ],
  },
  {
    group: 'Measure',
    tools: [
      { id: 'fib', label: 'Fibonacci retracement', icon: AlignVerticalSpaceAround, keys: 'Alt+F' },
      { id: 'measure', label: 'Price range (measure)', icon: Ruler, keys: 'Alt+M' },
      { id: 'position', label: 'Long / short position (risk-reward)', icon: Scale, keys: 'Alt+P' },
    ],
  },
];

const WIDTHS = [1, 2, 3, 4] as const;

function IconToggle({
  label,
  active,
  onClick,
  disabled,
  icon: I,
}: {
  label: string;
  active?: boolean;
  onClick: () => void;
  disabled?: boolean;
  icon: Icon;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      aria-pressed={active}
      disabled={disabled}
      onClick={onClick}
      className={cn(
        'inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-md transition-colors disabled:cursor-not-allowed disabled:opacity-40',
        active ? 'bg-ink text-inverse' : 'text-ink-muted hover:bg-base-raised hover:text-ink',
      )}
    >
      <I className="h-4 w-4" aria-hidden />
    </button>
  );
}

const Sep = () => <span className="mx-1 h-5 w-px shrink-0 bg-line" aria-hidden />;

/**
 * The Draw toolbar under the chart toolbar: drawing tools, colour, width and dash for new or selected drawings,
 * magnet, keep drawing, lock, hide, undo, delete and clear. Drawings are this browser's own annotations.
 */
export function DrawToolbar({ instrument }: { instrument: string }) {
  const s = useDrawingStore();
  const [confirmClear, setConfirmClear] = useState(false);
  const drawings = s.byInstrument[instrument] ?? [];
  const selected = drawings.find((d) => d.id === s.selectedId) ?? null;
  const shown: DrawingStyle = selected ?? s.style;

  const applyStyle = (patch: Partial<DrawingStyle>) => {
    s.setStyle(patch);
    if (selected) s.update(instrument, { ...selected, ...patch } as Drawing);
  };

  return (
    <div className="flex flex-wrap items-center gap-0.5 border-b border-line px-2 py-1" role="toolbar" aria-label="Drawing tools" data-testid="draw-toolbar">
      {DRAW_TOOLS.map((g, gi) => (
        <div key={g.group} className="flex items-center gap-0.5" role="group" aria-label={g.group}>
          {gi > 0 && <Sep />}
          {g.tools.map((t) => (
            <IconToggle
              key={t.id}
              label={t.keys ? `${t.label} (${t.keys})` : t.label}
              icon={t.icon}
              active={s.tool === t.id}
              onClick={() => s.setTool(t.id === s.tool && t.id !== 'cursor' ? 'cursor' : t.id)}
            />
          ))}
        </div>
      ))}
      <Sep />
      <div className="flex items-center gap-1" role="group" aria-label={selected ? 'Selected drawing style' : 'New drawing style'}>
        {DRAWING_COLORS.map((c) => (
          <button
            key={c}
            type="button"
            aria-label={`Colour ${c}`}
            title={`Colour ${c}`}
            aria-pressed={shown.color.toUpperCase() === c}
            onClick={() => applyStyle({ color: c })}
            className={cn(
              'h-5 w-5 shrink-0 rounded-full border border-line-control transition-transform hover:scale-110',
              shown.color.toUpperCase() === c && 'ring-2 ring-ink ring-offset-1 ring-offset-base-card',
            )}
            style={{ backgroundColor: c }}
          />
        ))}
        <label className="sr-only" htmlFor="draw-width">
          Line width
        </label>
        <select
          id="draw-width"
          value={shown.width}
          onChange={(e) => applyStyle({ width: Number(e.target.value) })}
          className="field num ml-1 h-7 w-14 px-1.5 text-xs"
        >
          {WIDTHS.map((w) => (
            <option key={w} value={w}>
              {w}px
            </option>
          ))}
        </select>
        <button
          type="button"
          aria-pressed={shown.dashed}
          aria-label="Dashed line"
          title="Dashed line"
          onClick={() => applyStyle({ dashed: !shown.dashed })}
          className={cn(
            'h-7 rounded-md px-2 text-xs',
            shown.dashed ? 'bg-ink text-inverse' : 'text-ink-muted hover:bg-base-raised hover:text-ink',
          )}
        >
          - - -
        </button>
      </div>
      <Sep />
      <IconToggle label="Magnet: snap to candle open, high, low or close" icon={Magnet} active={s.magnet} onClick={() => s.setMagnet(!s.magnet)} />
      <IconToggle label="Keep drawing (stay on the tool after each drawing)" icon={Repeat2} active={s.keepDrawing} onClick={() => s.setKeepDrawing(!s.keepDrawing)} />
      <IconToggle label={s.locked ? 'Unlock drawings' : 'Lock drawings'} icon={s.locked ? Lock : LockOpen} active={s.locked} onClick={() => s.setLocked(!s.locked)} />
      <IconToggle label={s.hidden ? 'Show drawings' : 'Hide drawings'} icon={s.hidden ? EyeOff : Eye} active={s.hidden} onClick={() => s.setHidden(!s.hidden)} />
      <IconToggle label="Undo (Ctrl+Z)" icon={Undo2} disabled={!(s.past[instrument]?.length)} onClick={() => s.undo(instrument)} />
      <IconToggle
        label="Delete selected drawing (Delete)"
        icon={Trash2}
        disabled={!selected || s.locked}
        onClick={() => selected && s.remove(instrument, selected.id)}
      />
      <button
        type="button"
        disabled={drawings.length === 0 || s.locked}
        onClick={() => setConfirmClear(true)}
        className="ml-1 h-7 rounded-md px-2 text-xs text-ink-muted hover:bg-base-raised hover:text-ink disabled:cursor-not-allowed disabled:opacity-40"
      >
        Clear all
      </button>
      <ConfirmDialog
        open={confirmClear}
        title="Clear all drawings?"
        description={`This removes all ${drawings.length} drawings on ${instrument}, on every timeframe. Undo (Ctrl+Z) can bring them back during this visit.`}
        confirmLabel="Clear all"
        tone="danger"
        onConfirm={() => {
          s.clear(instrument);
          setConfirmClear(false);
        }}
        onCancel={() => setConfirmClear(false)}
      />
      <span className="ml-auto hidden text-2xs text-neutral lg:inline">
        {s.tool === 'cursor'
          ? drawings.length
            ? `${drawings.length} drawing${drawings.length === 1 ? '' : 's'} · click one to select, drag to move, Delete to remove`
            : 'Pick a tool, then click or drag on the chart'
          : s.tool === 'channel'
            ? 'Drag the centre line, then click to set the width'
            : 'Click and drag, or click two points · Esc to cancel'}
      </span>
    </div>
  );
}
