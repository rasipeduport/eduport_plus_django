import { Fragment } from 'react';
import { useLocation, Link } from 'react-router-dom';

import { SidebarTrigger } from '@/components/ui/sidebar';
import { Separator } from '@/components/ui/separator';
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbLink,
  BreadcrumbList,
  BreadcrumbPage,
  BreadcrumbSeparator,
} from '@/components/ui/breadcrumb';
import { BdeMobileHeader } from '@/components/bde-mobile-header';
import { useIsMobile } from '@/hooks/use-mobile';
import { getBreadcrumbs } from '@/lib/breadcrumbs';

export default function AppHeader({ bde = false, user }) {
  const { pathname } = useLocation();
  const items = getBreadcrumbs(pathname);
  const isMobile = useIsMobile();

  // A BDE's phone shows its own app bar; every other role, and every wider screen, the breadcrumb.
  if (bde && isMobile) return <BdeMobileHeader user={user} />;

  return (
    <header className="bg-background fixed z-50 flex h-16 w-full shrink-0 items-center gap-2 transition-[width,height] ease-linear group-has-data-[collapsible=icon]/sidebar-wrapper:h-12">
      <div className="flex items-center gap-2 px-4">
        <SidebarTrigger className="-ml-1" />
        <Separator orientation="vertical" className="mr-2 data-[orientation=vertical]:h-4" />
        {items.length > 0 && (
          <Breadcrumb>
            <BreadcrumbList>
              {items.map((item, index) => {
                const isLast = index === items.length - 1;
                return (
                  <Fragment key={item.label}>
                    {index > 0 && <BreadcrumbSeparator />}
                    <BreadcrumbItem>
                      {isLast ? (
                        <BreadcrumbPage>{item.label}</BreadcrumbPage>
                      ) : (
                        <BreadcrumbLink asChild>
                          <Link to={item.href ?? '#'}>{item.label}</Link>
                        </BreadcrumbLink>
                      )}
                    </BreadcrumbItem>
                  </Fragment>
                );
              })}
            </BreadcrumbList>
          </Breadcrumb>
        )}
      </div>
    </header>
  );
}
