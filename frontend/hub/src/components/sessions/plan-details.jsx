import { ExternalLinkIcon, FileXIcon, InfoIcon, Loader2Icon } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { EmptyState } from '@/components/page/page';
import { ErrorState } from '@/components/page/states';
import { useSyllabusPdf } from '@/components/sales/syllabus-pdf';
import { studentPlanPdfUrl } from '@/lib/sales';

/** Why the plan PDF could not be shown, in this drawer's words (the shared PDF messages speak of syllabuses). */
function problemMessage(error, refusal) {
  if (refusal?.status === 404) return 'This student is not among yours.';
  if (refusal?.status === 403 && refusal.code !== 'CSRF_FAILED') return 'You cannot open this student’s plan.';
  return error;
}

/**
 * The New Session drawer's "View plan details": the student's tuition plan PDF -- the quote of the plan in their
 * class quota, as the parent was given it (GET /api/sales/students/<id>/plan/pdf/) -- in the shared PDF preview,
 * over the drawer, which keeps everything entered. A student with no quoted plan gets an empty state instead of
 * any other document. Styled as the link it replaces.
 */
export function PlanDetailsButton({ studentId }) {
  const pdf = useSyllabusPdf({ snapshot: true });
  const loading = pdf.pending === 'preview';
  const missing = pdf.refusal?.code === 'NO_PLAN_PDF';
  // Trying again cannot help a student who is not the viewer's, or a viewer who may not open it.
  const retriable = ![401, 403, 404].includes(pdf.refusal?.status);
  const open = () => pdf.preview(studentPlanPdfUrl(studentId));

  return (
    <>
      <button
        type="button"
        onClick={open}
        disabled={!studentId || loading}
        aria-busy={loading || undefined}
        className="bg-muted/40 hover:bg-muted text-foreground mt-2 flex w-full cursor-pointer items-center gap-2 rounded-md border px-3 py-2 text-left text-sm transition-colors disabled:cursor-default"
      >
        <InfoIcon className="text-muted-foreground size-4 shrink-0" />
        <span>View plan details</span>
        {loading ? (
          <Loader2Icon className="text-muted-foreground ml-auto size-3.5 shrink-0 animate-spin" aria-hidden="true" />
        ) : (
          <ExternalLinkIcon className="text-muted-foreground ml-auto size-3.5 shrink-0" />
        )}
      </button>
      {pdf.dialog}
      <Dialog open={Boolean(pdf.error)} onOpenChange={(next) => !next && pdf.clearError()}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Plan details</DialogTitle>
            <DialogDescription>
              {missing ? 'The tuition plan PDF for this student.' : 'The plan PDF could not be opened.'}
            </DialogDescription>
          </DialogHeader>
          {missing ? (
            <EmptyState
              icon={FileXIcon}
              title="No plan PDF for this student"
              description="Their classes did not come from a quoted Eduport Plus plan (for example, a student moved over from the sheets), so there is no tuition plan PDF to show."
              className="py-10"
            />
          ) : (
            <ErrorState message={problemMessage(pdf.error, pdf.refusal)} onRetry={retriable ? open : undefined} pending={loading} />
          )}
          <DialogFooter>
            <Button type="button" onClick={pdf.clearError}>
              Close
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
