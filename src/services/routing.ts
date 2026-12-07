export type AppRoute = '/' | '/login' | '/register' | '/app';

export interface RouteGuardInput {
  route: AppRoute;
  isLiveConfigured: boolean;
  isAuthenticated: boolean;
}

export interface RouteGuardResult {
  resolvedRoute: AppRoute;
  redirected: boolean;
  notice: string | null;
}

export interface HistoryLike {
  pushState: (data: unknown, unused: string, url?: string | URL | null) => void;
  replaceState: (data: unknown, unused: string, url?: string | URL | null) => void;
}

export interface WindowNavigationLike {
  location: { pathname: string };
  history: HistoryLike;
  addEventListener: (type: 'popstate', listener: () => void) => void;
  removeEventListener: (type: 'popstate', listener: () => void) => void;
  scrollTo?: (options: { top: number; behavior?: ScrollBehavior }) => void;
}

/**
 * Normalize an incoming URL pathname to one of the four supported SPA routes.
 * Unknown paths safely resolve back to `/` so visitors never land on an empty screen.
 */
export function normalizePathname(pathname: string): AppRoute {
  const cleaned = (pathname || '/').trim().replace(/\/+$/, '') || '/';
  if (cleaned === '/') return '/';
  if (cleaned === '/login') return '/login';
  if (cleaned === '/register') return '/register';
  if (cleaned === '/app' || cleaned.startsWith('/app/')) return '/app';
  return '/';
}

/**
 * Enforce live-mode authentication guards while allowing explicit preview-mode
 * exploration at `/app` without fabricating credentials or sessions.
 */
export function computeRouteGuard({
  route,
  isLiveConfigured,
  isAuthenticated,
}: RouteGuardInput): RouteGuardResult {
  if (isLiveConfigured && route === '/app' && !isAuthenticated) {
    return {
      resolvedRoute: '/login',
      redirected: true,
      notice: 'Sign in with your FastAPI workspace account to access the dashboard.',
    };
  }

  if (isLiveConfigured && isAuthenticated && (route === '/login' || route === '/register')) {
    return {
      resolvedRoute: '/app',
      redirected: true,
      notice: null,
    };
  }

  return {
    resolvedRoute: route,
    redirected: false,
    notice: null,
  };
}

export function getBrowserWindow(): WindowNavigationLike | null {
  if (typeof window === 'undefined') return null;
  return window;
}

export function syncHistoryRoute(
  win: WindowNavigationLike | null,
  target: AppRoute,
  options?: { replace?: boolean }
): void {
  if (!win) return;
  const current = normalizePathname(win.location.pathname);
  if (current === target && !options?.replace) return;

  if (options?.replace) {
    win.history.replaceState({ route: target }, '', target);
  } else {
    win.history.pushState({ route: target }, '', target);
  }
}

export function subscribePopState(
  win: WindowNavigationLike | null,
  onRouteChange: (nextRoute: AppRoute) => void
): () => void {
  if (!win) return () => {};
  const listener = () => {
    onRouteChange(normalizePathname(win.location.pathname));
  };
  win.addEventListener('popstate', listener);
  return () => {
    win.removeEventListener('popstate', listener);
  };
}
