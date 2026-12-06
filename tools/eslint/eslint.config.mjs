// Page script lint (run: tools/lint.sh). Real mistakes only: undefined names, unused names, duplicates, unreachable code.
// Browser globals are listed by hand so no extra package is needed.
const browser = Object.fromEntries(['window','document','navigator','localStorage','sessionStorage','performance','console','setTimeout','clearTimeout','setInterval','clearInterval',
  'requestAnimationFrame','cancelAnimationFrame','atob','btoa','getComputedStyle','innerWidth','innerHeight','Event','ErrorEvent','KeyboardEvent','MouseEvent','PointerEvent','PromiseRejectionEvent',
  'Uint8Array','Int16Array','Float32Array','Math','JSON','Date','Map','Set','Promise','Object','Array','String','Number','Boolean','Error','Symbol','URL','Image','Blob','TextEncoder','AudioContext','webkitAudioContext',
  'crypto','isFinite','isNaN','parseInt','parseFloat','encodeURIComponent','decodeURIComponent','alert','confirm','prompt'].map(n => [n, 'readonly']));
export default [{
  files: ['**/*.js'],
  languageOptions: { ecmaVersion: 2022, sourceType: 'script', globals: browser },
  linterOptions: { reportUnusedDisableDirectives: 'off' },
  rules: {
    'no-undef': 'error',
    'no-unused-vars': ['warn', { args: 'none', caughtErrors: 'none', vars: 'all', varsIgnorePattern: '^(startProduction|receiveBridge)$' }],   // these two are called by the native window, not by the page
    'no-redeclare': 'error',
    'no-dupe-keys': 'error',
    'no-dupe-args': 'error',
    'no-duplicate-case': 'error',
    'no-unreachable': 'error',
    'no-const-assign': 'error',
    'no-func-assign': 'error',
    'no-self-assign': 'error',
    'no-cond-assign': 'error',
    'no-constant-condition': ['error', { checkLoops: false }],
    'no-fallthrough': 'error',
    'no-sparse-arrays': 'error',
    'no-unsafe-negation': 'error',
    'use-isnan': 'error',
    'valid-typeof': 'error',
    'no-shadow-restricted-names': 'error',
    'no-loss-of-precision': 'error',
    'no-empty': ['warn', { allowEmptyCatch: true }],
  },
}];
