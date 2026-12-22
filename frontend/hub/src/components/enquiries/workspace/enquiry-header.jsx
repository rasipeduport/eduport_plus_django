import { MessageCircleIcon, PhoneIcon } from 'lucide-react';

import { Avatar, AvatarFallback } from '@/components/ui/avatar';
import { Button } from '@/components/ui/button';
import { ShareLinkButtons } from '@/components/dashboard/share-link-buttons';
import { EnquiryStatusBadge } from '@/components/enquiries/enquiry-badges';
import { phoneLinks } from '@/lib/enquiries';
import { getInitials } from '@/lib/utils';

/**
 * Who the enquiry is about and how to reach them: the student, where the
 * enquiry stands, the parent and their number, where it came from -- with
 * Call and WhatsApp, and the BDE's own booking links (`canShareLinks`) sent to
 * this parent's WhatsApp from their menus.
 */
export function EnquiryHeader({ enquiry, canShareLinks }) {
  const links = phoneLinks(enquiry.phone_dial_code, enquiry.phone_number);
  return (
    <div className="flex flex-wrap items-start justify-between gap-4 max-md:gap-3">
      <div className="flex min-w-0 items-center gap-4 max-md:items-start max-md:gap-3">
        <Avatar className="size-14 rounded-full max-md:size-11" aria-hidden="true">
          <AvatarFallback className="size-14 rounded-full text-lg max-md:size-11 max-md:text-base">{getInitials(enquiry.student_name, null)}</AvatarFallback>
        </Avatar>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="truncate text-2xl font-semibold tracking-tight max-md:text-xl">{enquiry.student_name}</h1>
            <EnquiryStatusBadge enquiry={enquiry} />
          </div>
          <p className="text-muted-foreground mt-1 flex flex-wrap gap-x-3 gap-y-1 text-sm max-md:mt-0.5 max-md:gap-y-0">
            {enquiry.grade ? <span>{enquiry.grade}</span> : null}
            <span>Parent: {enquiry.parent_name}</span>
            <span className="tabular-nums">{enquiry.phone}</span>
            {/* A phone says it shorter: "Source: ...". */}
            <span className="max-md:inline-block max-md:first-letter:uppercase">
              <span className="max-md:hidden">Original enquiry </span>source: {enquiry.source_label}
            </span>
          </p>
        </div>
      </div>
      <div className="flex flex-col gap-2 sm:items-end max-md:w-full max-md:items-stretch md:max-lg:w-full md:max-lg:flex-row md:max-lg:flex-wrap md:max-lg:items-center">
        {links ? (
          <div className="flex flex-wrap gap-2 max-md:grid max-md:grid-cols-2">
            <Button asChild>
              <a href={links.tel}>
                <PhoneIcon />
                Call
              </a>
            </Button>
            <Button variant="outline" asChild>
              <a href={links.whatsapp} target="_blank" rel="noopener noreferrer">
                <MessageCircleIcon />
                WhatsApp
              </a>
            </Button>
          </div>
        ) : null}
        {canShareLinks ? (
          <ShareLinkButtons recipient={{ dialCode: enquiry.phone_dial_code, number: enquiry.phone_number }} />
        ) : null}
      </div>
    </div>
  );
}
