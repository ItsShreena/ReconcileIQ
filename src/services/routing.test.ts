import assert from 'node:assert/strict';
import test from 'node:test';
import {
  computeRouteGuard,
  normalizePathname,
  subscribePopState,
  syncHistoryRoute,
  type WindowNavigationLike,
} from './routing.ts';

function createMockWindow(initialPath = '/'): WindowNavigationLike & {
  back: () => void;
  forward: () => void;
  historyStack: string[];
  historyIndex: number;
} {
  const stack: string[] = [initialPath];
  let index = 0;
  const listeners = new Set<() => void>();

  const win: WindowNavigationLike & {
    back: () => void;
    forward: () => void;
    historyStack: string[];
    historyIndex: number;
  } = {
    location: {
      get pathname() {
        return stack[index];
      },
    },
    history: {
      pushState(_data, _unused, url) {
        const next = typeof url === 'string' ? url : '/';
        stack.splice(index + 1);
        stack.push(next);
        index = stack.length - 1;
      },
      replaceState(_data, _unused, url) {
        const next = typeof url === 'string' ? url : '/';
        stack[index] = next;
      },
    },
    addEventListener(type, listener) {
      if (type === 'popstate') listeners.add(listener);
    },
    removeEventListener(type, listener) {
      if (type === 'popstate') listeners.delete(listener);
    },
    back() {
      if (index > 0) {
        index -= 1;
        listeners.forEach((fn) => fn());
      }
    },
    forward() {
      if (index < stack.length - 1) {
        index += 1;
        listeners.forEach((fn) => fn());
      }
    },
    get historyStack() {
      return [...stack];
    },
    get historyIndex() {
      return index;
    },
  };

  return win;
}

test('normalizePathname resolves known SPA routes and falls back unknown paths to /', () => {
  assert.equal(normalizePathname('/'), '/');
  assert.equal(normalizePathname(''), '/');
  assert.equal(normalizePathname('/login'), '/login');
  assert.equal(normalizePathname('/login/'), '/login');
  assert.equal(normalizePathname('/register'), '/register');
  assert.equal(normalizePathname('/app'), '/app');
  assert.equal(normalizePathname('/app/reconciliation'), '/app');
  assert.equal(normalizePathname('/nonexistent-page'), '/');
});

test('computeRouteGuard protects /app in live mode and redirects authenticated users out of /login and /register', () => {
  const unauthApp = computeRouteGuard({
    route: '/app',
    isLiveConfigured: true,
    isAuthenticated: false,
  });
  assert.equal(unauthApp.resolvedRoute, '/login');
  assert.equal(unauthApp.redirected, true);
  assert.ok(unauthApp.notice);

  const authLogin = computeRouteGuard({
    route: '/login',
    isLiveConfigured: true,
    isAuthenticated: true,
  });
  assert.equal(authLogin.resolvedRoute, '/app');
  assert.equal(authLogin.redirected, true);

  const authRegister = computeRouteGuard({
    route: '/register',
    isLiveConfigured: true,
    isAuthenticated: true,
  });
  assert.equal(authRegister.resolvedRoute, '/app');
  assert.equal(authRegister.redirected, true);

  const authLanding = computeRouteGuard({
    route: '/',
    isLiveConfigured: true,
    isAuthenticated: true,
  });
  assert.equal(authLanding.resolvedRoute, '/');
  assert.equal(authLanding.redirected, false);
});

test('computeRouteGuard permits preview-mode access across /, /login, /register, and /app without fake auth', () => {
  for (const route of ['/', '/login', '/register', '/app'] as const) {
    const result = computeRouteGuard({
      route,
      isLiveConfigured: false,
      isAuthenticated: false,
    });
    assert.equal(result.resolvedRoute, route);
    assert.equal(result.redirected, false);
    assert.equal(result.notice, null);
  }
});

test('History API pushState, replaceState, and browser Back/Forward popstate navigation behave consistently', () => {
  const mockWin = createMockWindow('/');
  const observed: string[] = [];

  const unsubscribe = subscribePopState(mockWin, (nextRoute) => {
    const guard = computeRouteGuard({
      route: nextRoute,
      isLiveConfigured: true,
      isAuthenticated: false,
    });
    if (guard.redirected) {
      syncHistoryRoute(mockWin, guard.resolvedRoute, { replace: true });
    }
    observed.push(guard.resolvedRoute);
  });

  syncHistoryRoute(mockWin, '/login');
  syncHistoryRoute(mockWin, '/register');
  syncHistoryRoute(mockWin, '/app'); // Simulates post-auth navigation into /app

  assert.deepEqual(mockWin.historyStack, ['/', '/login', '/register', '/app']);

  // Browser Back from /app -> /register
  mockWin.back();
  assert.equal(observed.at(-1), '/register');

  // Browser Back again -> /login
  mockWin.back();
  assert.equal(observed.at(-1), '/login');

  // Browser Forward -> /register
  mockWin.forward();
  assert.equal(observed.at(-1), '/register');

  // Browser Forward into /app while signed out in live mode triggers guard replace -> /login
  mockWin.forward();
  assert.equal(observed.at(-1), '/login');
  assert.equal(mockWin.location.pathname, '/login');

  unsubscribe();
});
