import { motion } from 'framer-motion';
import { BookOpen, ClipboardCheck, ClipboardList } from 'lucide-react';
import { Card } from '../ui/card';
import { InfoTip } from './info-tip';

// `info`: how the tile's percentage is worked out (backend exams.services
// build_scorecard: marks earned over marks available, per category).
const META = {
  homework: {
    icon: BookOpen, color: 'text-info', bg: 'bg-info-subtle', bar: 'bg-info',
    info: 'Calculated using the total marks you earned across all scored homework, divided by the total available marks.',
  },
  exam: {
    icon: ClipboardList, color: 'text-primary', bg: 'bg-primary-subtle', bar: 'bg-primary',
    info: 'Calculated using the total marks you earned across all scored chapter exams, divided by the total available marks.',
  },
  additional_exam: {
    icon: ClipboardCheck, color: 'text-warning', bg: 'bg-warning-subtle', bar: 'bg-warning',
    info: 'Calculated using the total marks you earned across all scored additional exams, divided by the total available marks.',
  },
};

function CategoryInfo({ stat, meta, periodNote, className }) {
  return (
    <InfoTip label={`How the ${stat.label} score is calculated`} className={className}>
      <p>{meta.info}</p>
      {periodNote && <p className="text-text-muted mt-1">{periodNote}</p>}
    </InfoTip>
  );
}

/** Homework / Chapter Exams / Additional Exams marks-based tiles (Learn CategoryBreakdown). */
export function CategoryBreakdown({ categories, periodNote }) {
  return (
    <div className="grid grid-cols-3 gap-2 sm:gap-3">
      {categories.map((stat) => {
        const m = META[stat.category] || META.exam;
        const Icon = m.icon;
        return (
          // Phones: three compact tiles in one row, the title free to wrap,
          // the figures pinned to the bottom so they line up across the row.
          // From sm up: the original stacked tile, unchanged.
          <Card key={stat.category} padding="md" className="relative flex min-w-0 flex-col p-3 sm:block sm:p-4">
            {/* Top-right, as on the Overall card; the titles keep clear of it. */}
            <CategoryInfo stat={stat} meta={m} periodNote={periodNote} className="absolute top-2 right-2 sm:top-3 sm:right-3" />
            <div className="flex shrink-0 items-center gap-2 sm:pr-6">
              <div className={`${m.bg} flex h-8 w-8 items-center justify-center rounded-xl`}>
                <Icon className={`${m.color} h-4 w-4`} />
              </div>
              <span className="text-text-secondary hidden min-w-0 truncate text-xs font-semibold sm:block">{stat.label}</span>
            </div>
            <span className="text-text-secondary mt-2 block text-xs leading-tight font-semibold break-words sm:hidden">{stat.label}</span>
            <div className="mt-auto min-w-0 pt-2 sm:pt-0">
              <div className="sm:mt-3">
                <p className="text-text-primary text-xl font-bold tabular-nums sm:text-2xl">{stat.avg == null ? '–' : `${stat.avg}%`}</p>
                <p className="text-text-muted text-[11px] sm:text-xs">{stat.count} scored</p>
              </div>
              <div className="bg-surface-muted mt-2 h-1.5 overflow-hidden rounded-full sm:mt-3">
                <motion.div className={`${m.bar} h-full rounded-full`} initial={{ width: 0 }} animate={{ width: `${stat.avg ?? 0}%` }} transition={{ duration: 0.8, ease: 'easeOut' }} />
              </div>
            </div>
          </Card>
        );
      })}
    </div>
  );
}
