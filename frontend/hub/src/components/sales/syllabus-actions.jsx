import { useEffect } from 'react';
import { DownloadIcon, EyeIcon, FileSearchIcon, MessageCircleIcon, Share2Icon } from 'lucide-react';

import { cataloguePdfUrl, salesPdfError, syllabusWhatsAppMessage } from '@/lib/sales';
import { whatsAppUrl } from '@/lib/enquiries';
import { canSharePdf } from '@/lib/reports';
import { Button } from '@/components/ui/button';
import { SharePdfButton } from '@/components/reports/share-pdf-button';
import { useSyllabusPdf } from '@/components/sales/syllabus-pdf';
import { cn } from '@/lib/utils';

/** "Preview syllabus PDF", which a phone's tile shortens to "Preview". */
function PdfAction({ verb, tiles }) {
  return (
    <span>
      {verb}
      <span className={tiles ? 'bde:max-md:hidden' : undefined}> syllabus PDF</span>
    </span>
  );
}

// On a BDE's phone, with `tiles`, the actions are equal buttons side by side, each an icon over a short name.
const TILES = [
  'bde:max-md:grid bde:max-md:grid-flow-col bde:max-md:auto-cols-fr bde:max-md:gap-1.5',
  'bde:max-md:[&>div]:min-w-0 bde:max-md:[&>div]:items-stretch',
  'bde:max-md:[&_[data-slot=button]]:h-auto bde:max-md:[&_[data-slot=button]]:min-h-13 bde:max-md:[&_[data-slot=button]]:w-full',
  'bde:max-md:[&_[data-slot=button]]:flex-col bde:max-md:[&_[data-slot=button]]:gap-1 bde:max-md:[&_[data-slot=button]]:px-1',
  'bde:max-md:[&_[data-slot=button]]:text-[11px]',
];

/** The same authenticated PDF actions in both catalogue entry points. */
export function SyllabusActions({ syllabus, enquiry, disabled = false, onRefused, compact = false, tiles = false }) {
  const pdf = useSyllabusPdf();
  const url = cataloguePdfUrl(syllabus.id);
  const params = { revision: syllabus.revision };
  const request = { url, params };
  useEffect(() => {
    if (pdf.refusal?.code === 'REVISION_CHANGED') onRefused?.(pdf.refusal);
  }, [pdf.refusal, onRefused]);
  const message = syllabusWhatsAppMessage([syllabus.title, syllabus.subtitle].filter(Boolean).join(' – '), enquiry?.parent_name);
  const whatsapp = whatsAppUrl(enquiry?.phone_dial_code, enquiry?.phone_number, message) ?? `https://wa.me/?text=${encodeURIComponent(message)}`;
  const PreviewIcon = compact ? EyeIcon : FileSearchIcon;
  const ShareIcon = compact ? Share2Icon : MessageCircleIcon;
  return (
    <div className="flex flex-col gap-2">
      <div className={cn('flex flex-wrap gap-2', tiles && TILES)}>
        <Button variant="outline" size="sm" disabled={disabled || Boolean(pdf.pending)} onClick={() => pdf.preview(request)}>
          <PreviewIcon className="size-4" /> {compact ? 'Preview' : <PdfAction verb="Preview" tiles={tiles} />}
        </Button>
        <Button variant="outline" size="sm" disabled={disabled || Boolean(pdf.pending)} onClick={() => pdf.download(request)}>
          <DownloadIcon className="size-4" /> {compact ? 'Download' : <PdfAction verb="Download" tiles={tiles} />}
        </Button>
        <Button variant="outline" size="sm" asChild>
          <a
            href={whatsapp}
            target="_blank"
            rel="noopener noreferrer"
            aria-label={`Share ${syllabus.title} through WhatsApp`}
            title={compact ? 'Open WhatsApp, then attach the downloaded syllabus PDF.' : undefined}
          >
            <ShareIcon className="size-4" /> {compact ? 'Share' : 'WhatsApp'}
          </a>
        </Button>
        {!disabled && canSharePdf() ? (
          <SharePdfButton
            key={`${syllabus.id}:${syllabus.revision}`}
            url={url}
            params={params}
            title={syllabus.title}
            text={message}
            label={`Share PDF for ${syllabus.title}`}
            pdfError={salesPdfError}
            fallbackName="syllabus.pdf"
          />
        ) : null}
      </div>
      {/* <p className="text-muted-foreground text-xs">
        Download and attach the PDF in WhatsApp, or use Share PDF on a supported device. A parent link is not available.
      </p> */}
      {pdf.error ? (
        <p role="alert" className="text-destructive text-xs">
          {pdf.error}
        </p>
      ) : null}
      {pdf.dialog}
    </div>
  );
}
