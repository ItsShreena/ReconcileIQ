import React from 'react';
import {
  Activity,
  ArrowLeftRight,
  BookOpen,
  FileBarChart2,
  GitCompareArrows,
  LayoutDashboard,
  Settings,
  UploadCloud,
  X,
} from 'lucide-react';
import type { NavSectionId } from '../../types/reconciliation';

export interface NavItem {
  id: NavSectionId;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
}

export const SIDEBAR_NAV_ITEMS: NavItem[] = [
  { id: 'overview', label: 'Overview', icon: LayoutDashboard },
  { id: 'reconciliation', label: 'Reconciliation', icon: GitCompareArrows },
  { id: 'transactions', label: 'Transactions', icon: ArrowLeftRight },
  { id: 'ledger', label: 'Ledger', icon: BookOpen },
  { id: 'imports', label: 'Imports', icon: UploadCloud },
  { id: 'reports', label: 'Reports', icon: FileBarChart2 },
  { id: 'audit-trail', label: 'Audit Trail', icon: Activity },
  { id: 'settings', label: 'Settings', icon: Settings },
];

interface SidebarProps {
  activeSection: NavSectionId;
  onSelectSection: (section: NavSectionId) => void;
  workspaceName: string;
  baseCurrency: string;
  userRole: string | null;
  mobileOpen: boolean;
  onCloseMobile: () => void;
  isAuthenticated: boolean;
  isLiveConfigured: boolean;
  onNavigateHome: () => void;
  onSignOut: () => void;
}

export const Sidebar: React.FC<SidebarProps> = ({
  activeSection,
  onSelectSection,
  workspaceName,
  baseCurrency,
  userRole,
  mobileOpen,
  onCloseMobile,
  isAuthenticated,
  isLiveConfigured,
  onNavigateHome,
  onSignOut,
}) => {
  const navContent = (
    <div className="flex h-full flex-col justify-between bg-[#141513] border-r border-[#D6C5A5]/12 px-4">
      <div>
        {/* Brand Identity — aligned to TopHeader height */}
        <div className="flex min-h-[78px] items-center justify-between gap-3 px-2 py-3.5 border-b border-[#D6C5A5]/12">
          <div className="min-w-0">
            <button
              type="button"
              onClick={() => {
                onNavigateHome();
                onCloseMobile();
              }}
              className="text-left font-display text-2xl font-semibold tracking-tight text-[#F3EBDD] hover:text-[#D6C5A5] transition-colors leading-none whitespace-nowrap"
            >
              Reconcile<span className="text-[#D6C5A5]">IQ</span>
            </button>
            <p className="mt-1.5 text-[11px] leading-tight text-[#A7A69E] truncate">
              Every transaction. Accounted for.
            </p>
          </div>
          <button
            type="button"
            onClick={onCloseMobile}
            aria-label="Close navigation menu"
            className="lg:hidden inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-[#D6C5A5]/15 bg-[#242521] text-[#A7A69E] hover:text-[#F3EBDD] transition-colors"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {/* Exact 8 Primary Navigation Items */}
        <nav aria-label="Primary navigation" className="py-5 space-y-1">
          {SIDEBAR_NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const isActive = activeSection === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => {
                  onSelectSection(item.id);
                  onCloseMobile();
                }}
                aria-current={isActive ? 'page' : undefined}
                className={`group flex h-10 w-full items-center gap-3 rounded-lg px-3 text-sm font-medium transition-colors whitespace-nowrap ${
                  isActive
                    ? 'bg-[#242521] text-[#F3EBDD] border border-[#D6C5A5]/25'
                    : 'text-[#A7A69E] hover:bg-[#242521]/60 hover:text-[#F3EBDD] border border-transparent'
                }`}
              >
                <Icon
                  className={`h-4 w-4 shrink-0 transition-colors ${
                    isActive ? 'text-[#D6C5A5]' : 'text-[#A7A69E] group-hover:text-[#D6C5A5]'
                  }`}
                />
                <span className="truncate">{item.label}</span>
              </button>
            );
          })}
        </nav>
      </div>

      {/* Workspace Summary & Session Footer */}
      <div className="py-5 border-t border-[#D6C5A5]/10 px-2 space-y-3">
        <div>
          <div className="text-xs text-[#A7A69E]">Active workspace</div>
          <div className="mt-1 flex items-baseline justify-between gap-2">
            <span className="truncate text-sm font-medium text-[#F3EBDD]">{workspaceName}</span>
            <span className="font-mono text-xs text-[#D6C5A5] tabular-nums shrink-0">
              {baseCurrency}
            </span>
          </div>
          <div className="mt-1 text-xs text-[#A7A69E]">
            {isLiveConfigured
              ? userRole
                ? `FastAPI · ${userRole}`
                : 'FastAPI Workspace'
              : 'Preview Shell · Unconfigured'}
          </div>
        </div>

        <div className="flex items-center justify-between gap-2 pt-3 border-t border-[#D6C5A5]/8 text-xs">
          <button
            type="button"
            onClick={() => {
              onNavigateHome();
              onCloseMobile();
            }}
            className="inline-flex min-h-[32px] items-center text-[#A7A69E] hover:text-[#F3EBDD] transition-colors whitespace-nowrap"
          >
            Public Home
          </button>
          {isAuthenticated && (
            <button
              type="button"
              onClick={() => {
                onSignOut();
                onCloseMobile();
              }}
              className="inline-flex min-h-[32px] items-center text-[#D6C5A5] hover:underline whitespace-nowrap"
            >
              Sign Out
            </button>
          )}
        </div>
      </div>
    </div>
  );

  return (
    <>
      {/* Fixed Desktop Sidebar */}
      <aside className="hidden lg:fixed lg:inset-y-0 lg:left-0 lg:z-30 lg:block lg:w-[252px]">
        {navContent}
      </aside>

      {/* Mobile Drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <div
            className="fixed inset-0 bg-black/70"
            onClick={onCloseMobile}
            aria-hidden="true"
          />
          <aside className="relative z-10 w-[264px] max-w-[85vw]">{navContent}</aside>
        </div>
      )}
    </>
  );
};
