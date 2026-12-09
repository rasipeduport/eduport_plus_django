import { useMemo, useRef, useState } from 'react';
import { Search, X } from 'lucide-react';
import { ExamCard } from './exam-card';
import { AdditionalExamCard } from './additional-exam-card';
import { cn } from '../../lib/utils';

const tabs = ['Scheduled', 'Past'];

const CATEGORIES = [
  { value: 'all', label: 'All' },
  { value: 'chapter', label: 'Chapter Exams' },
  { value: 'additional', label: 'Additional Exams' },
];
const CATEGORY_NOUN = { chapter: 'chapter exams', additional: 'additional exams', all: 'exams' };

/**
 * Scheduled / Past tabs over both exam kinds (Learn ExamsList). Scheduled:
 * chapter exams still scheduled plus additional exams assigned or submitted.
 * Past: attended or cancelled chapter exams plus scored additional exams.
 * Within the tab, a category filter (All / Chapter Exams / Additional Exams)
 * and a search by exam name narrow the list; both persist across the tabs.
 */
export function ExamsList({ exams, additionalExams }) {
  const [activeTab, setActiveTab] = useState('Scheduled');
  const [category, setCategory] = useState('all');
  const [query, setQuery] = useState('');
  const searchRef = useRef(null);

  const filteredExams = useMemo(() => {
    const rows = exams || [];
    if (activeTab === 'Past') return rows.filter((e) => ['attended', 'cancelled'].includes((e.status || '').toLowerCase()));
    return rows.filter((e) => (e.status || '').toLowerCase() === 'scheduled');
  }, [exams, activeTab]);

  const filteredAdditional = useMemo(() => {
    const rows = additionalExams || [];
    if (activeTab === 'Past') return rows.filter((e) => (e.status || '').toLowerCase() === 'scored');
    return rows.filter((e) => ['assigned', 'submitted'].includes((e.status || '').toLowerCase()));
  }, [additionalExams, activeTab]);

  // Category and name search on top of the tab's own rule; nothing is fetched or changed.
  const term = query.trim().toLowerCase();
  const matches = (name) => !term || (name || '').toLowerCase().includes(term);
  const shownExams = category === 'additional' ? [] : filteredExams.filter((e) => matches(e.chapter_name));
  const shownAdditional = category === 'chapter' ? [] : filteredAdditional.filter((e) => matches(e.title));

  const tabEmpty = filteredExams.length === 0 && filteredAdditional.length === 0;
  const showHeaders = shownExams.length > 0 && shownAdditional.length > 0;
  const empty = shownExams.length === 0 && shownAdditional.length === 0;
  const clearSearch = () => {
    setQuery('');
    searchRef.current?.focus();
  };
  const clearFilters = () => {
    setQuery('');
    setCategory('all');
  };

  return (
    <div className="space-y-4 md:space-y-6">
      <div className="space-y-3">
        <div role="tablist" className="border-border-light bg-surface-muted inline-flex w-full rounded-xl border p-1 sm:w-auto">
          {tabs.map((tab) => (
            <button
              key={tab}
              type="button"
              onClick={() => setActiveTab(tab)}
              className={cn(
                'min-h-10 flex-1 rounded-lg px-4 py-1.5 text-sm font-semibold transition-all duration-150 cursor-pointer sm:flex-none lg:min-h-0',
                activeTab === tab ? 'bg-surface-elevated text-text-primary shadow-card' : 'text-text-muted hover:text-text-secondary'
              )}
            >
              {tab}
            </button>
          ))}
        </div>

        {!tabEmpty && (
          <>
            <div role="radiogroup" aria-label="Exam type" className="flex flex-wrap gap-1.5">
              {CATEGORIES.map((c) => (
                <button
                  key={c.value}
                  type="button"
                  role="radio"
                  aria-checked={category === c.value}
                  onClick={() => setCategory(c.value)}
                  className={cn(
                    'h-9 cursor-pointer rounded-full border px-2.5 text-xs font-semibold transition-colors duration-150 sm:h-8 sm:px-3',
                    category === c.value
                      ? 'border-primary bg-primary text-white'
                      : 'border-border-light bg-surface-elevated text-text-secondary hover:bg-surface-muted'
                  )}
                >
                  {c.label}
                </button>
              ))}
            </div>
            <div className="relative sm:max-w-sm">
              <Search className="text-text-muted pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2" aria-hidden="true" />
              <input
                ref={searchRef}
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Escape' && query) {
                    e.preventDefault();
                    setQuery('');
                  }
                }}
                placeholder="Search exams by name"
                aria-label="Search exams by name"
                autoComplete="off"
                enterKeyHint="search"
                // 16px on phones: iOS Safari zooms into smaller inputs on focus.
                className="border-border-light bg-surface-elevated text-text-primary placeholder:text-text-muted focus:border-border focus:ring-primary/20 h-11 w-full rounded-xl border pr-10 pl-9 text-base focus:ring-2 focus:outline-none sm:h-10 sm:text-sm [&::-webkit-search-cancel-button]:appearance-none"
              />
              {query && (
                <button
                  type="button"
                  onClick={clearSearch}
                  aria-label="Clear search"
                  className="text-text-muted hover:text-text-secondary absolute top-1/2 right-1.5 flex h-8 w-8 -translate-y-1/2 cursor-pointer items-center justify-center rounded-lg"
                >
                  <X className="h-4 w-4" />
                </button>
              )}
            </div>
          </>
        )}
      </div>

      {tabEmpty ? (
        <div className="flex flex-col items-center justify-center py-12 text-center">
          <p className="text-text-primary text-sm font-semibold">{activeTab === 'Past' ? 'No past exams yet' : 'No exams scheduled'}</p>
          <p className="text-text-muted mt-1 text-xs">
            {activeTab === 'Past' ? 'Exams you complete will appear here with their scores.' : 'Chapter and additional exams set by your mentor will show up here.'}
          </p>
        </div>
      ) : empty ? (
        <div className="flex flex-col items-center justify-center py-12 text-center">
          <p className="text-text-primary text-sm font-semibold">
            {term ? `No ${CATEGORY_NOUN[category]} match “${query.trim()}”` : `No ${activeTab === 'Past' ? 'past' : 'scheduled'} ${CATEGORY_NOUN[category]}`}
          </p>
          <p className="text-text-muted mt-1 text-xs">
            {term
              ? `Nothing in ${activeTab === 'Past' ? 'Past' : 'Scheduled'} has that name. Check the spelling or clear the filters.`
              : 'Switch to All to see every exam in this tab.'}
          </p>
          <button
            type="button"
            onClick={clearFilters}
            className="border-border-light bg-surface-elevated text-text-primary hover:bg-surface-muted mt-4 h-9 cursor-pointer rounded-full border px-4 text-xs font-semibold"
          >
            {term ? 'Clear filters' : 'Show all exams'}
          </button>
        </div>
      ) : (
        <div className="space-y-5">
          {shownExams.length > 0 && (
            <section className="space-y-3">
              {showHeaders && <h2 className="text-text-secondary text-xs font-semibold uppercase tracking-wide">Chapter Exams</h2>}
              <div className="space-y-3 md:max-lg:grid md:max-lg:grid-cols-2 md:max-lg:items-start md:max-lg:gap-4 md:max-lg:space-y-0">
                {shownExams.map((exam) => (
                  <ExamCard key={exam.id} exam={exam} />
                ))}
              </div>
            </section>
          )}
          {shownAdditional.length > 0 && (
            <section className="space-y-3">
              {showHeaders && <h2 className="text-text-secondary text-xs font-semibold uppercase tracking-wide">Additional Exams</h2>}
              <div className="space-y-3 md:max-lg:grid md:max-lg:grid-cols-2 md:max-lg:items-start md:max-lg:gap-4 md:max-lg:space-y-0">
                {shownAdditional.map((exam) => (
                  <AdditionalExamCard key={exam.id} exam={exam} />
                ))}
              </div>
            </section>
          )}
        </div>
      )}
    </div>
  );
}
