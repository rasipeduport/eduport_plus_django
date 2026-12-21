import { MenuIcon } from 'lucide-react';
import { useLocation } from 'react-router-dom';

import { Avatar, AvatarFallback, AvatarImage } from '@/components/ui/avatar';
import { Button } from '@/components/ui/button';
import { useSidebar } from '@/components/ui/sidebar';
import { useFollowUpsCount } from '@/hooks/use-follow-ups-due-today';
import { getBreadcrumbs } from '@/lib/breadcrumbs';

// Pages the Hub draws no breadcrumb for, named here for the app bar.
const UNNAMED_PAGES = { '/activity': 'Activity' };

/** The name of the page at `pathname`: the last step of its breadcrumb. */
function pageTitle(pathname) {
  return getBreadcrumbs(pathname).at(-1)?.label ?? UNNAMED_PAGES[pathname] ?? 'Eduport Plus';
}

/**
 * A BDE's app bar on a phone: the menu (marked with the follow-ups due today,
 * as the sidebar's Follow-ups item counts them), the page's name, and who is
 * signed in. The account menu itself stays in the sidebar, under the menu.
 */
export function BdeMobileHeader({ user }) {
  const { pathname } = useLocation();
  const { toggleSidebar } = useSidebar();
  const due = useFollowUpsCount();

  return (
    <header className="bg-background fixed z-50 flex h-14 w-full items-center gap-2 border-b px-2">
      <Button
        variant="ghost"
        size="icon"
        className="relative"
        onClick={toggleSidebar}
        data-slot="sidebar-trigger"
        data-sidebar="trigger"
      >
        <MenuIcon className="size-5" aria-hidden="true" />
        <span className="sr-only">
          Open menu{due > 0 ? ` (${due} ${due === 1 ? 'follow-up' : 'follow-ups'} due today)` : ''}
        </span>
        {due > 0 ? (
          <span
            aria-hidden="true"
            className="bg-destructive absolute top-0.5 right-0 flex h-4 min-w-4 items-center justify-center rounded-full px-1 text-[10px] font-semibold text-white"
          >
            {due > 99 ? '99+' : due}
          </span>
        ) : null}
      </Button>
      {/* The page's own heading stays for screen readers; this is what a sighted reader sees of it. */}
      <p aria-hidden="true" className="min-w-0 flex-1 truncate text-base font-semibold">
        {pageTitle(pathname)}
      </p>
      <Avatar className="mr-2">
        <AvatarImage src={user.avatar} alt="" />
        <AvatarFallback className="text-xs">{user.initials}</AvatarFallback>
      </Avatar>
    </header>
  );
}
