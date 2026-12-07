import React, { useState } from 'react';
import {
  ArrowRight,
  Check,
  Database,
  FileSpreadsheet,
  GitCompareArrows,
  Lock,
  Menu,
  ShieldCheck,
  Sparkles,
  X,
} from 'lucide-react';
import type { AppRoute } from '../services/routing';

interface LandingPageViewProps {
  isLiveConfigured: boolean;
  isAuthenticated: boolean;
  onNavigate: (route: AppRoute) => void;
  onOpenBlueprint: () => void;
}

interface IllustrativeSampleCase {
  id: string;
  bankDescription: string;
  bankReference: string;
  ledgerCounterparty: string;
  ledgerEntryId: string;
  amount: string;
  direction: 'debit' | 'credit';
  stageLabel: string;
  statusLabel: string;
  statusTone: 'matched' | 'ai' | 'review';
  confidence: string;
  dateDelta: string;
  fuzzyScore: string;
  explanation: string;
  clues: string[];
  uncertaintyFlags: string[];
}

const ILLUSTRATIVE_CASES: IllustrativeSampleCase[] = [
  {
    id: 'sample-stage-4',
    bankDescription: 'SQ *BLUE BOTTLE COFFEE SFO',
    bankReference: 'POS-99412',
    ledgerCounterparty: 'Blue Bottle Coffee Co.',
    ledgerEntryId: 'BILL-2026-0418',
    amount: '-48.00',
    direction: 'debit',
    stageLabel: 'Stage 4 · Gemini AI',
    statusLabel: 'AI Suggested · Pending Approval',
    statusTone: 'ai',
    confidence: '89.2%',
    dateDelta: '1 day',
    fuzzyScore: '86.4%',
    explanation:
      'Processor prefix "SQ *" strips to Blue Bottle Coffee, matching the exact signed outflow (-$48.00) and settlement window against BILL-2026-0418.',
    clues: [
      'Exact signed amount parity (-48.00 debit)',
      'Account stream match (Operating Checking)',
      'Merchant token alignment after processor normalization',
    ],
    uncertaintyFlags: ['Abbreviated location suffix SFO vs full entity name'],
  },
  {
    id: 'sample-stage-1',
    bankDescription: 'ACH AMAZON WEB SERVICES INC',
    bankReference: 'INV-1001',
    ledgerCounterparty: 'Amazon Web Services LLC',
    ledgerEntryId: 'LED-AWS-1001',
    amount: '-420.00',
    direction: 'debit',
    stageLabel: 'Stage 1 · Exact',
    statusLabel: 'Auto-Matched',
    statusTone: 'matched',
    confidence: '100.0%',
    dateDelta: '0 days',
    fuzzyScore: '94.0%',
    explanation:
      'Invoice reference INV-1001, signed amount (-420.00), debit direction, and transaction date match deterministically with no competing candidates.',
    clues: [
      'Direct invoice reference parity (INV-1001)',
      'Zero-day settlement lag',
      'Signed NUMERIC(14,2) equality verified',
    ],
    uncertaintyFlags: [],
  },
  {
    id: 'sample-stage-3',
    bankDescription: 'WIRE TRANSFER ACME LOGISTICS',
    bankReference: 'REF-4402',
    ledgerCounterparty: 'Acme Freight & Logistics',
    ledgerEntryId: 'LED-7720',
    amount: '-1,250.00',
    direction: 'debit',
    stageLabel: 'Stage 3 · Fuzzy',
    statusLabel: 'Needs Review',
    statusTone: 'review',
    confidence: '78.5%',
    dateDelta: '3 days',
    fuzzyScore: '83.0%',
    explanation:
      'Two open ledger entries share the same signed amount within the clearing window. Held in the human review queue until an accountant confirms the target entry.',
    clues: [
      'Exact signed amount parity (-1,250.00 debit)',
      'Within ±5 day configured clearing window',
    ],
    uncertaintyFlags: ['Ambiguity separation below 10.0 pt threshold'],
  },
];

export const LandingPageView: React.FC<LandingPageViewProps> = ({
  isLiveConfigured,
  isAuthenticated,
  onNavigate,
  onOpenBlueprint,
}) => {
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [selectedCaseId, setSelectedCaseId] = useState<string>(ILLUSTRATIVE_CASES[0].id);

  const activeCase =
    ILLUSTRATIVE_CASES.find((c) => c.id === selectedCaseId) ?? ILLUSTRATIVE_CASES[0];

  const scrollToSection = (sectionId: string) => {
    setMobileMenuOpen(false);
    const el = document.getElementById(sectionId);
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  };

  const primaryActionRoute: AppRoute = isAuthenticated
    ? '/app'
    : isLiveConfigured
      ? '/register'
      : '/login';

  const primaryActionLabel = isAuthenticated ? 'Open Workspace' : 'Get Started';

  return (
    <div className="min-h-screen bg-[#171817] text-[#F3EBDD]">
      {/* Strict 3-Zone Editorial Top Navigation Bar */}
      <header className="sticky top-0 z-30 border-b border-[#D6C5A5]/12 bg-[#171817]/95 backdrop-blur-sm">
        <div className="rq-public-container flex h-[72px] items-center justify-between gap-8">
          {/* Zone 1: Single-element brand wordmark */}
          <button
            type="button"
            onClick={() => onNavigate('/')}
            className="font-display text-2xl font-semibold tracking-tight text-[#F3EBDD] whitespace-nowrap shrink-0 leading-none focus-visible:outline-2 focus-visible:outline-offset-4 focus-visible:outline-[#D6C5A5]"
          >
            Reconcile<span className="text-[#D6C5A5]">IQ</span>
          </button>

          {/* Zone 2: Concise single-line navigation links */}
          <nav
            aria-label="Public navigation"
            className="hidden md:flex items-center gap-8 text-sm font-medium text-[#A7A69E]"
          >
            <button
              type="button"
              onClick={() => scrollToSection('how-it-works')}
              className="inline-flex h-9 items-center hover:text-[#F3EBDD] transition-colors whitespace-nowrap shrink-0"
            >
              How It Works
            </button>
            <button
              type="button"
              onClick={() => scrollToSection('capabilities')}
              className="inline-flex h-9 items-center hover:text-[#F3EBDD] transition-colors whitespace-nowrap shrink-0"
            >
              Capabilities
            </button>
            <button
              type="button"
              onClick={() => scrollToSection('security')}
              className="inline-flex h-9 items-center hover:text-[#F3EBDD] transition-colors whitespace-nowrap shrink-0"
            >
              Security
            </button>
            <button
              type="button"
              onClick={() => onNavigate(isAuthenticated ? '/app' : '/login')}
              className="inline-flex h-9 items-center hover:text-[#F3EBDD] transition-colors whitespace-nowrap shrink-0"
            >
              {isAuthenticated ? 'Dashboard' : 'Sign In'}
            </button>
          </nav>

          {/* Zone 3: Single primary action (+ mobile menu trigger) */}
          <div className="flex items-center gap-3 shrink-0">
            <button
              type="button"
              onClick={() => onNavigate(primaryActionRoute)}
              className="champagne-nav-cta hidden sm:inline-flex h-9 items-center justify-center gap-2 rounded-lg bg-[#D6C5A5] px-4 text-xs font-semibold text-[#171817] hover:bg-[#E4D6BA] whitespace-nowrap shrink-0"
            >
              <span>{primaryActionLabel}</span>
              <ArrowRight className="h-3.5 w-3.5" />
            </button>

            <button
              type="button"
              onClick={() => setMobileMenuOpen((prev) => !prev)}
              aria-label={mobileMenuOpen ? 'Close navigation menu' : 'Open navigation menu'}
              aria-expanded={mobileMenuOpen}
              className="md:hidden inline-flex h-10 w-10 items-center justify-center rounded-lg border border-[#D6C5A5]/20 bg-[#242521] text-[#F3EBDD] hover:border-[#D6C5A5]/45 transition-colors"
            >
              {mobileMenuOpen ? <X className="h-4 w-4" /> : <Menu className="h-4 w-4" />}
            </button>
          </div>
        </div>

        {/* Compact Mobile Dropdown */}
        {mobileMenuOpen && (
          <div className="md:hidden border-t border-[#D6C5A5]/10 bg-[#1B1C1A] px-6 py-4 space-y-3">
            <div className="flex flex-col space-y-1 text-sm text-[#A7A69E]">
              <button
                type="button"
                onClick={() => scrollToSection('how-it-works')}
                className="flex min-h-[40px] items-center text-left hover:text-[#F3EBDD]"
              >
                How It Works
              </button>
              <button
                type="button"
                onClick={() => scrollToSection('capabilities')}
                className="flex min-h-[40px] items-center text-left hover:text-[#F3EBDD]"
              >
                Capabilities
              </button>
              <button
                type="button"
                onClick={() => scrollToSection('security')}
                className="flex min-h-[40px] items-center text-left hover:text-[#F3EBDD]"
              >
                Security
              </button>
              <button
                type="button"
                onClick={() => {
                  setMobileMenuOpen(false);
                  onNavigate(isAuthenticated ? '/app' : '/login');
                }}
                className="flex min-h-[40px] items-center text-left hover:text-[#F3EBDD]"
              >
                {isAuthenticated ? 'Open Workspace' : 'Sign In'}
              </button>
            </div>
            <div className="pt-3 border-t border-[#D6C5A5]/10 flex flex-col gap-2.5">
              <button
                type="button"
                onClick={() => {
                  setMobileMenuOpen(false);
                  onNavigate(primaryActionRoute);
                }}
                className="rq-btn-primary w-full"
              >
                {primaryActionLabel}
              </button>
              {!isLiveConfigured && (
                <button
                  type="button"
                  onClick={() => {
                    setMobileMenuOpen(false);
                    onNavigate('/app');
                  }}
                  className="rq-btn-outline-champagne w-full"
                >
                  Open Dashboard Preview
                </button>
              )}
            </div>
          </div>
        )}
      </header>

      <main>
        {/* Hero Section + Illustrative Product Dashboard Preview */}
        <section className="relative overflow-hidden">
          <div
            aria-hidden="true"
            className="champagne-glow-hero-copy absolute -top-24 -left-24 h-[540px] w-[680px]"
          />
          <div className="rq-public-container relative py-14 sm:py-16 lg:py-24">
            <div className="grid grid-cols-1 gap-10 lg:grid-cols-12 lg:items-center lg:gap-12">
              {/* Editorial Value Proposition */}
              <div className="relative z-10 lg:col-span-5 space-y-6">
                <p className="text-xs font-medium tracking-wide text-[#D6C5A5]">
                  Bank-to-Ledger Reconciliation · Human-Verified Settlement
                </p>

                <h1 className="font-display text-[clamp(2.4rem,4vw,3.75rem)] leading-[1.06] font-semibold tracking-tight text-[#F3EBDD] [text-wrap:balance]">
                  Every transaction. Accounted for.
                </h1>

                <p className="max-w-xl text-base leading-relaxed text-[#A7A69E]">
                  ReconcileIQ reconciles bank statement lines against your business ledger through
                  deterministic matching stages and advisory AI disambiguation—preserving exact
                  signed amounts and requiring accountant sign-off before any entry settles.
                </p>

                <div className="flex flex-col sm:flex-row sm:flex-wrap sm:items-center gap-3 pt-1">
                  <button
                    type="button"
                    onClick={() => onNavigate(primaryActionRoute)}
                    className="champagne-cta-glow inline-flex h-11 w-full sm:w-auto items-center justify-center gap-2 rounded-lg bg-[#D6C5A5] px-5 text-sm font-semibold text-[#171817] hover:bg-[#E4D6BA] whitespace-nowrap shrink-0"
                  >
                    <span>{primaryActionLabel}</span>
                    <ArrowRight className="h-4 w-4" />
                  </button>

                  <button
                    type="button"
                    onClick={() => scrollToSection('capabilities')}
                    className="inline-flex h-11 w-full sm:w-auto items-center justify-center gap-2 rounded-lg border border-[#D6C5A5]/30 bg-[#242521] px-5 text-sm font-medium text-[#F3EBDD] hover:border-[#D6C5A5]/60 hover:bg-[#2C2D28] transition-colors whitespace-nowrap shrink-0"
                  >
                    <span>Explore Features</span>
                  </button>
                </div>

                <div className="pt-3 border-t border-[#D6C5A5]/10 text-xs text-[#A7A69E] flex flex-wrap items-center gap-x-3 gap-y-2">
                  {isLiveConfigured ? (
                    <>
                      <span>Already have a workspace?</span>
                      <button
                        type="button"
                        onClick={() => onNavigate('/login')}
                        className="font-medium text-[#D6C5A5] hover:underline"
                      >
                        Sign In to Your Account
                      </button>
                    </>
                  ) : (
                    <>
                      <span>Preview environment active without backend DB</span>
                      <span aria-hidden="true">·</span>
                      <button
                        type="button"
                        onClick={() => onNavigate('/app')}
                        className="font-medium text-[#D6C5A5] hover:underline"
                      >
                        Open Dashboard Preview
                      </button>
                    </>
                  )}
                </div>
              </div>

              {/* Framed Illustrative Dashboard Preview */}
              <div className="relative lg:col-span-7">
                <div
                  aria-hidden="true"
                  className="champagne-glow-hero-preview absolute -inset-12"
                />
                <div className="champagne-preview-frame relative rounded-xl border border-[#D6C5A5]/22 bg-[#242521] overflow-hidden">
                  {/* Preview Framing Header (Explicitly Labeled Illustrative) */}
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#D6C5A5]/12 bg-[#1D1E1B] px-5 py-3 text-xs">
                    <span className="font-medium text-[#F3EBDD]">
                      Reconciliation Queue Preview
                    </span>
                    <span className="font-mono text-[11px] text-[#C79248]">
                      Illustrative Sample Workflow · Not Live Data
                    </span>
                  </div>

                  {/* Summary Strip inside Preview (Symmetric 1px Hairline Grid) */}
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-px border-b border-[#D6C5A5]/10 bg-[#D6C5A5]/10">
                    {[
                      { label: 'Sample Bank Lines', val: '1,240', color: 'text-[#F3EBDD]', highlight: false },
                      { label: 'Deterministic Match', val: '91.4%', color: 'text-[#4F8A6B]', highlight: false },
                      { label: 'AI Suggested', val: '62', color: 'text-[#D6C5A5]', highlight: true },
                      { label: 'Needs Review', val: '45', color: 'text-[#C79248]', highlight: false },
                    ].map((stat) => (
                      <div
                        key={stat.label}
                        className={`bg-[#1B1C1A] px-4 py-3.5 ${stat.highlight ? 'champagne-metric-highlight' : ''}`}
                      >
                        <div className="text-[11px] text-[#A7A69E] truncate">{stat.label}</div>
                        <div className={`mt-1 font-mono text-base font-medium tabular-nums ${stat.color}`}>
                          {stat.val}
                        </div>
                      </div>
                    ))}
                  </div>

                  {/* Interactive Sample Selector + Inspector Split */}
                  <div className="grid grid-cols-1 md:grid-cols-12">
                    {/* Left: Selectable Illustrative Rows */}
                    <div className="md:col-span-7 flex flex-col border-b md:border-b-0 md:border-r border-[#D6C5A5]/10">
                      <div className="border-b border-[#D6C5A5]/10 px-4 py-2.5 text-[11px] text-[#A7A69E] bg-[#1D1E1B]/50">
                        Select an illustrative row to inspect match evidence
                      </div>
                      <div className="flex-1 grid grid-rows-3 divide-y divide-[#D6C5A5]/10">
                        {ILLUSTRATIVE_CASES.map((item) => {
                          const active = item.id === activeCase.id;
                          return (
                            <button
                              key={item.id}
                              type="button"
                              onClick={() => setSelectedCaseId(item.id)}
                              className={`flex w-full flex-col justify-center px-4 py-3.5 text-left transition-colors ${
                                active ? 'champagne-active-row' : 'hover:bg-[#2C2D28]/50'
                              }`}
                            >
                              <div className="flex w-full items-start justify-between gap-3">
                                <div className="min-w-0">
                                  <div className="text-xs font-medium text-[#F3EBDD] truncate">
                                    {item.bankDescription}
                                  </div>
                                  <div className="mt-1 text-[11px] text-[#A7A69E] truncate">
                                    {item.ledgerCounterparty} · {item.ledgerEntryId}
                                  </div>
                                </div>
                                <div className="text-right shrink-0">
                                  <div className="font-mono text-xs tabular-nums text-[#F3EBDD]">
                                    {item.amount}
                                  </div>
                                  <div className="mt-1 font-mono text-[11px] text-[#D6C5A5] tabular-nums">
                                    {item.confidence}
                                  </div>
                                </div>
                              </div>
                              <div className="mt-2 flex w-full items-center justify-between gap-2 text-[11px]">
                                <span className="font-mono text-[#A7A69E]">{item.stageLabel}</span>
                                <span
                                  className={
                                    item.statusTone === 'matched'
                                      ? 'text-[#4F8A6B]'
                                      : item.statusTone === 'ai'
                                        ? 'text-[#D6C5A5]'
                                        : 'text-[#C79248]'
                                  }
                                >
                                  {item.statusLabel}
                                </span>
                              </div>
                            </button>
                          );
                        })}
                      </div>
                    </div>

                    {/* Right: Illustrative Evidence Inspector */}
                    <div className="md:col-span-5 p-4 sm:p-5 bg-[#171817]/60 flex flex-col justify-between gap-4">
                      <div className="space-y-3">
                        <div className="flex items-center justify-between gap-2 text-[11px] text-[#A7A69E] border-b border-[#D6C5A5]/10 pb-2.5">
                          <span className="font-medium text-[#F3EBDD]">Evidence Inspector</span>
                          <span className="font-mono text-[#D6C5A5] shrink-0">{activeCase.stageLabel}</span>
                        </div>

                        <div className="space-y-2 text-[11px]">
                          <div className="flex items-baseline justify-between gap-4">
                            <span className="text-[#A7A69E]">Signed Amount</span>
                            <span className="font-mono tabular-nums text-[#F3EBDD] text-right shrink-0">
                              {activeCase.amount} ({activeCase.direction})
                            </span>
                          </div>
                          <div className="flex items-baseline justify-between gap-4">
                            <span className="text-[#A7A69E]">Date Delta</span>
                            <span className="font-mono tabular-nums text-[#F3EBDD] text-right shrink-0">
                              {activeCase.dateDelta}
                            </span>
                          </div>
                          <div className="flex items-baseline justify-between gap-4">
                            <span className="text-[#A7A69E]">Text Similarity</span>
                            <span className="font-mono tabular-nums text-[#F3EBDD] text-right shrink-0">
                              {activeCase.fuzzyScore}
                            </span>
                          </div>
                        </div>

                        <p className="text-[11px] leading-relaxed text-[#A7A69E] border-t border-[#D6C5A5]/10 pt-3">
                          {activeCase.explanation}
                        </p>

                        {activeCase.uncertaintyFlags.length > 0 && (
                          <div className="rounded-lg border border-[#A45F3C]/40 bg-[#242521] px-3 py-2 text-[11px] text-[#D6C5A5]">
                            Uncertainty: {activeCase.uncertaintyFlags[0]}
                          </div>
                        )}
                      </div>

                      <div className="pt-3 border-t border-[#D6C5A5]/10 text-[11px] leading-relaxed text-[#A7A69E]">
                        Advisory checks never settle ledgers without explicit human review.
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* Section 2: How It Works (3-Step Editorial Sequence) */}
        <section id="how-it-works" className="relative overflow-hidden border-t border-[#D6C5A5]/10 bg-[#1B1C1A]">
          <div
            aria-hidden="true"
            className="champagne-glow-section-accent absolute inset-x-0 top-0 h-72"
          />
          <div className="rq-public-container relative py-16 sm:py-20 lg:py-24">
            <div className="max-w-2xl">
              <p className="text-xs font-medium text-[#D6C5A5]">Workflow</p>
              <h2 className="mt-2 font-display text-3xl sm:text-4xl font-semibold tracking-tight text-[#F3EBDD] [text-wrap:balance]">
                From raw CSV exports to audited reconciliation.
              </h2>
              <p className="mt-3 text-sm leading-relaxed text-[#A7A69E]">
                Every stage separates deterministic arithmetic from advisory AI reasoning so
                financial totals stay intact across imports and human sign-off.
              </p>
            </div>

            <div className="mt-12 grid grid-cols-1 gap-8 md:grid-cols-3 border-t border-[#D6C5A5]/12 pt-10">
              {[
                {
                  step: '01. Ingest & Normalize',
                  title: 'Column mapping with duplicate protection',
                  body: 'Upload bank statement and ledger CSVs with flexible column mapping. Signed inflows, outflows, debit/credit pairs, and raw source rows are preserved alongside SHA-256 file and occurrence-indexed row hashes.',
                },
                {
                  step: '02. Four-Stage Matching',
                  title: 'Deterministic rules first, Gemini AI last',
                  body: 'Transactions pass sequentially through Stage 1 Exact IDs, Stage 2 Amount & Date Window, and Stage 3 RapidFuzz similarity. Only unresolved lines advance to Stage 4 Gemini disambiguation within hard financial gates.',
                },
                {
                  step: '03. Human Sign-Off',
                  title: 'Accountant review and audit history',
                  body: 'Reviewers inspect exact deltas, supporting evidence, and uncertainty flags before confirming or rejecting proposals. Confirmed pairs enforce strict one-to-one settlement and append to an immutable audit log.',
                },
              ].map((item) => (
                <div key={item.step} className="flex flex-col gap-3">
                  <div className="font-mono text-xs text-[#A45F3C]">{item.step}</div>
                  <h3 className="font-display text-xl lg:text-2xl font-semibold leading-snug text-[#F3EBDD] md:min-h-[3.5rem]">
                    {item.title}
                  </h3>
                  <p className="text-sm leading-relaxed text-[#A7A69E]">{item.body}</p>
                </div>
              ))}
            </div>
          </div>
        </section>

        {/* Section 3: Key Capabilities (Asymmetric Bento Layout) */}
        <section id="capabilities" className="border-t border-[#D6C5A5]/10">
          <div className="rq-public-container py-16 sm:py-20 lg:py-24">
            <div className="flex flex-col gap-4 md:flex-row md:items-end md:justify-between">
              <div className="max-w-2xl">
                <p className="text-xs font-medium text-[#D6C5A5]">Capabilities</p>
                <h2 className="mt-2 font-display text-3xl sm:text-4xl font-semibold tracking-tight text-[#F3EBDD] [text-wrap:balance]">
                  Built for finance teams that inspect every match.
                </h2>
              </div>
              <button
                type="button"
                onClick={() => onNavigate(primaryActionRoute)}
                className="inline-flex h-9 items-center gap-2 text-xs font-medium text-[#D6C5A5] hover:underline self-start md:self-auto whitespace-nowrap shrink-0"
              >
                <span>{isAuthenticated ? 'Go to Workspace' : 'Create Workspace Account'}</span>
                <ArrowRight className="h-3.5 w-3.5" />
              </button>
            </div>

            <div className="mt-10 grid grid-cols-1 gap-6 lg:grid-cols-12">
              {/* Marquee Card 1 */}
              <div className="rq-card-pad lg:col-span-7 flex flex-col justify-between gap-5">
                <div className="space-y-3">
                  <div className="flex items-center justify-between gap-3 text-xs text-[#D6C5A5]">
                    <span className="font-medium">Automated Deterministic Reconciliation</span>
                    <GitCompareArrows className="h-4 w-4 shrink-0 text-[#A45F3C]" />
                  </div>
                  <h3 className="font-display text-2xl font-semibold leading-snug text-[#F3EBDD]">
                    Strict financial parity before fuzzy or AI scoring
                  </h3>
                  <p className="text-sm leading-relaxed text-[#A7A69E]">
                    External IDs, invoice references, signed amounts, directions, and account
                    streams are checked deterministically first. Configurable date windows and
                    ambiguity gap checks hold close competitors for human review rather than forcing
                    risky auto-matches.
                  </p>
                </div>
                <div className="pt-3 border-t border-[#D6C5A5]/10 flex flex-wrap gap-x-6 gap-y-2 text-xs font-mono text-[#A7A69E]">
                  <span>Stage 1 · Exact ID</span>
                  <span>Stage 2 · Date Window</span>
                  <span>Stage 3 · RapidFuzz</span>
                </div>
              </div>

              {/* Marquee Card 2 */}
              <div className="rq-card-pad lg:col-span-5 flex flex-col justify-between gap-5">
                <div className="space-y-3">
                  <div className="flex items-center justify-between gap-3 text-xs text-[#D6C5A5]">
                    <span className="font-medium">Advisory AI Suggestions</span>
                    <Sparkles className="h-4 w-4 shrink-0 text-[#A45F3C]" />
                  </div>
                  <h3 className="font-display text-2xl font-semibold leading-snug text-[#F3EBDD]">
                    Bounded Gemini reasoning, never auto-confirmed
                  </h3>
                  <p className="text-sm leading-relaxed text-[#A7A69E]">
                    Stage 4 sends at most five financially gated candidates to server-side Gemini,
                    caps model confidence influence, and automatically downgrades competing
                    same-ledger suggestions to review.
                  </p>
                </div>
                <div className="pt-3 border-t border-[#D6C5A5]/10 flex flex-wrap gap-x-6 gap-y-2 text-xs font-mono text-[#A7A69E]">
                  <span>Stage 4 · Gemini Advisory</span>
                  <span>Candidate Allowlist</span>
                </div>
              </div>

              {/* Supporting Capability 3 */}
              <div className="rq-card-pad lg:col-span-4 flex flex-col gap-3">
                <div className="flex items-center justify-between gap-3 text-xs text-[#D6C5A5]">
                  <span className="font-medium">Human Approval</span>
                  <Check className="h-4 w-4 shrink-0 text-[#4F8A6B]" />
                </div>
                <h3 className="font-display text-xl font-semibold leading-snug text-[#F3EBDD]">
                  Explicit Confirm, Reject &amp; Manual Match
                </h3>
                <p className="text-sm leading-relaxed text-[#A7A69E]">
                  Role-checked confirmations lock bank lines and ledger entries 1-to-1, releasing
                  superseded proposals cleanly when a match is settled or rejected.
                </p>
              </div>

              {/* Supporting Capability 4 */}
              <div className="rq-card-pad lg:col-span-4 flex flex-col gap-3">
                <div className="flex items-center justify-between gap-3 text-xs text-[#D6C5A5]">
                  <span className="font-medium">Transaction Visibility</span>
                  <FileSpreadsheet className="h-4 w-4 shrink-0 text-[#D6C5A5]" />
                </div>
                <h3 className="font-display text-xl font-semibold leading-snug text-[#F3EBDD]">
                  Normalized Bank &amp; Ledger Views
                </h3>
                <p className="text-sm leading-relaxed text-[#A7A69E]">
                  Filter bank transactions and ledger invoices by direction, status, and text while
                  retaining original imported strings for audit trace clarity.
                </p>
              </div>

              {/* Supporting Capability 5 */}
              <div className="rq-card-pad lg:col-span-4 flex flex-col gap-3">
                <div className="flex items-center justify-between gap-3 text-xs text-[#D6C5A5]">
                  <span className="font-medium">Audit Trail</span>
                  <Database className="h-4 w-4 shrink-0 text-[#A45F3C]" />
                </div>
                <h3 className="font-display text-xl font-semibold leading-snug text-[#F3EBDD]">
                  Append-Only Change Attribution
                </h3>
                <p className="text-sm leading-relaxed text-[#A7A69E]">
                  Every CSV upload, reconciliation execution, match decision, and setting edit
                  appends actor, prior state, updated state, and reason to PostgreSQL{' '}
                  <span className="font-mono text-xs">audit_events</span>.
                </p>
              </div>
            </div>
          </div>
        </section>

        {/* Section 4: Security & Architecture Controls (Secondary Technical Detail Section) */}
        <section id="security" className="border-t border-[#D6C5A5]/10 bg-[#1B1C1A]">
          <div className="rq-public-container py-16 sm:py-20 lg:py-24">
            <div className="grid grid-cols-1 gap-10 lg:grid-cols-12 lg:items-start">
              <div className="lg:col-span-5 space-y-4">
                <div className="inline-flex items-center gap-2 text-xs font-medium text-[#D6C5A5]">
                  <ShieldCheck className="h-4 w-4 shrink-0 text-[#4F8A6B]" />
                  <span>Verified Controls</span>
                </div>
                <h2 className="font-display text-3xl sm:text-4xl font-semibold tracking-tight text-[#F3EBDD] [text-wrap:balance]">
                  Financial integrity enforced at the database layer.
                </h2>
                <p className="text-sm leading-relaxed text-[#A7A69E]">
                  ReconcileIQ treats AI as strictly advisory. Monetary precision, tenant
                  isolation, and one-to-one settlement constraints are enforced directly inside
                  PostgreSQL and FastAPI.
                </p>
                <div className="pt-2">
                  <button
                    type="button"
                    onClick={onOpenBlueprint}
                    className="rq-btn-outline-champagne"
                  >
                    <Lock className="h-3.5 w-3.5" />
                    <span>Inspect Schema &amp; API Spec</span>
                  </button>
                </div>
              </div>

              <div className="lg:col-span-7 divide-y divide-[#D6C5A5]/10 border-y border-[#D6C5A5]/12">
                {[
                  {
                    title: 'Exact Fixed-Point Decimal Arithmetic',
                    detail:
                      'Monetary columns use PostgreSQL NUMERIC(14,2) with signed amounts and explicit raw source preservation—never floating-point rounding.',
                  },
                  {
                    title: 'One-to-One Active Settlement Constraints',
                    detail:
                      'Partial unique indexes (ix_matches_active_bank_line and ix_matches_active_ledger_entry) prevent active double-matching while allowing competing review candidates.',
                  },
                  {
                    title: 'SHA-256 File & Occurrence-Indexed Row Deduplication',
                    detail:
                      'Re-uploaded identical CSVs are blocked per workspace; overlapping exports use occurrence indexing so legitimate duplicate charges are preserved without duplicating across exports.',
                  },
                  {
                    title: 'Server-Side Gemini & Tenant-Scoped JWT RBAC',
                    detail:
                      'Gemini API credentials stay strictly server-side behind schema-validated allowlists. Workspace endpoints require Bearer JWTs, bcrypt hashes, and X-Workspace-ID role verification.',
                  },
                  {
                    title: 'Single-Workspace-Currency MVP Scope',
                    detail:
                      'Workspaces reconcile amounts in one configured ISO 4217 currency with no automatic FX conversion; explicit currency mismatches or unknown codes are blocked.',
                  },
                ].map((control) => (
                  <div
                    key={control.title}
                    className="py-4 sm:py-5 grid grid-cols-1 gap-2 sm:grid-cols-12 sm:items-baseline sm:gap-6"
                  >
                    <h3 className="text-sm font-semibold text-[#F3EBDD] sm:col-span-5">
                      {control.title}
                    </h3>
                    <p className="text-xs leading-relaxed text-[#A7A69E] sm:col-span-7">
                      {control.detail}
                    </p>
                  </div>
                ))}
              </div>
            </div>
          </div>
        </section>

        {/* Section 5: Final CTA */}
        <section className="border-t border-[#D6C5A5]/10">
          <div className="rq-public-container py-16 sm:py-20 lg:py-24">
            <div className="champagne-glow-cta-band rounded-xl border border-[#D6C5A5]/18 bg-[#242521] p-6 sm:p-8 lg:p-10 flex flex-col gap-6 md:flex-row md:items-center md:justify-between">
              <div className="relative z-10 max-w-xl space-y-2">
                <h2 className="font-display text-3xl font-semibold text-[#F3EBDD] [text-wrap:balance]">
                  Ready to reconcile your workspace ledger?
                </h2>
                <p className="text-sm leading-relaxed text-[#A7A69E]">
                  {isLiveConfigured
                    ? 'Create a workspace account or sign in to upload statements and run deterministic + AI reconciliation.'
                    : 'Create an account when connected to FastAPI, or inspect the interactive workspace preview now.'}
                </p>
              </div>
              <div className="relative z-10 flex flex-col sm:flex-row sm:flex-wrap sm:items-center gap-3 shrink-0">
                <button
                  type="button"
                  onClick={() => onNavigate(primaryActionRoute)}
                  className="champagne-cta-glow inline-flex h-11 w-full sm:w-auto items-center justify-center gap-2 rounded-lg bg-[#D6C5A5] px-5 text-sm font-semibold text-[#171817] hover:bg-[#E4D6BA] whitespace-nowrap shrink-0"
                >
                  <span>{primaryActionLabel}</span>
                  <ArrowRight className="h-4 w-4" />
                </button>
                <button
                  type="button"
                  onClick={() => onNavigate(isLiveConfigured ? '/login' : '/app')}
                  className="inline-flex h-11 w-full sm:w-auto items-center justify-center gap-2 rounded-lg border border-[#D6C5A5]/30 bg-[#171817] px-5 text-sm font-medium text-[#F3EBDD] hover:border-[#D6C5A5]/60 transition-colors whitespace-nowrap shrink-0"
                >
                  <span>{isLiveConfigured ? 'Sign In' : 'Open Dashboard Preview'}</span>
                </button>
              </div>
            </div>
          </div>
        </section>
      </main>

      {/* Quiet Footer */}
      <footer className="border-t border-[#D6C5A5]/10 bg-[#141513]">
        <div className="rq-public-container py-10 flex flex-col gap-6 sm:flex-row sm:items-center sm:justify-between text-xs text-[#A7A69E]">
          <div>
            <div className="font-display text-xl font-semibold text-[#F3EBDD]">
              Reconcile<span className="text-[#D6C5A5]">IQ</span>
            </div>
            <p className="mt-1">Every transaction. Accounted for.</p>
          </div>

          <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
            <button
              type="button"
              onClick={() => scrollToSection('how-it-works')}
              className="inline-flex min-h-[32px] items-center hover:text-[#F3EBDD] transition-colors whitespace-nowrap"
            >
              How It Works
            </button>
            <button
              type="button"
              onClick={() => scrollToSection('capabilities')}
              className="inline-flex min-h-[32px] items-center hover:text-[#F3EBDD] transition-colors whitespace-nowrap"
            >
              Capabilities
            </button>
            <button
              type="button"
              onClick={() => scrollToSection('security')}
              className="inline-flex min-h-[32px] items-center hover:text-[#F3EBDD] transition-colors whitespace-nowrap"
            >
              Security
            </button>
            <button
              type="button"
              onClick={() => onNavigate('/login')}
              className="inline-flex min-h-[32px] items-center hover:text-[#F3EBDD] transition-colors whitespace-nowrap"
            >
              Sign In
            </button>
            <button
              type="button"
              onClick={() => onNavigate('/app')}
              className="inline-flex min-h-[32px] items-center text-[#D6C5A5] hover:underline whitespace-nowrap"
            >
              {isLiveConfigured ? 'Workspace' : 'Dashboard Preview'}
            </button>
          </div>
        </div>
      </footer>
    </div>
  );
};
