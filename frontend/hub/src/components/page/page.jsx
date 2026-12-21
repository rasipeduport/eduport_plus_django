import { cn } from '@/lib/utils';

/**
 * The building blocks every page of the refreshed design shares: the page's
 * frame (Page), its heading row (PageHeader) and the state a page shows when
 * it has nothing to list yet (EmptyState). They hold no data of their own.
 */

/** A page's frame under the Hub's fixed header: centred, padded, its sections evenly spaced. */
export function Page({ className, children }) {
  return (
    <div
      className={cn(
        'container mx-auto flex flex-col gap-6 px-4 pt-20 pb-12 sm:px-6',
        'bde:max-md:gap-3 bde:max-md:px-3 bde:max-md:pt-17 bde:max-md:pb-8 bde:md:max-lg:gap-4 bde:md:max-lg:px-5',
        className
      )}
    >
      {children}
    </div>
  );
}

/**
 * The page's title and what it is for, with its main actions on the right
 * (below it on a phone); `actionsClassName` adds to the actions' row. With
 * `titleInAppBar`, a BDE's phone -- whose app bar already names the page --
 * keeps the heading for screen readers only and leaves the description out.
 */
export function PageHeader({ title, description, actions, className, actionsClassName, titleInAppBar = false }) {
  const inAppBar = titleInAppBar && 'bde:max-md:contents';
  return (
    <div className={cn('flex flex-wrap items-start justify-between gap-x-6 gap-y-3', inAppBar, className)}>
      <div className={cn('min-w-0 max-w-3xl', inAppBar)}>
        <h1 className={cn('text-2xl font-semibold tracking-tight', titleInAppBar ? 'bde:max-md:sr-only' : 'bde:max-md:text-xl')}>
          {title}
        </h1>
        {description ? (
          <p className={cn('text-muted-foreground mt-1 text-sm', titleInAppBar && 'bde:max-md:hidden')}>{description}</p>
        ) : null}
      </div>
      {actions ? <div className={cn('flex flex-wrap items-start gap-2 sm:justify-end', actionsClassName)}>{actions}</div> : null}
    </div>
  );
}

/** A page-sized empty state: an icon, what is (not) here, and what to do instead. */
export function EmptyState({ icon: Icon, title, description, action, className }) {
  return (
    <div
      className={cn('bg-card flex flex-col items-center rounded-xl border border-dashed px-6 py-14 text-center', className)}
    >
      {Icon ? (
        <span className="bg-muted text-muted-foreground mb-4 flex size-12 items-center justify-center rounded-full">
          <Icon className="size-6" aria-hidden="true" />
        </span>
      ) : null}
      <p className="font-medium">{title}</p>
      {description ? <p className="text-muted-foreground mt-1 max-w-md text-sm text-pretty">{description}</p> : null}
      {action ? <div className="mt-5">{action}</div> : null}
    </div>
  );
}
