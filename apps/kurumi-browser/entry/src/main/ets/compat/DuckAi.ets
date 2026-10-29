// ArkWeb 5.1 can loop in Lottie's trim-path interpolation after submitting a chat.
// Keep this scoped to decorative animations on Duck.ai, not its chat protocol.
export const DUCK_AI_COMPATIBILITY_SCRIPT: string = `
(() => {
  if (location.origin !== 'https://duck.ai' || window.__kurumiDuckAiCompatibility) return;
  const chunks = window.webpackChunkddg;
  if (!Array.isArray(chunks)) return;

  const stripTrimPaths = data => {
    if (!data || typeof data !== 'object') return;
    for (const key of Object.keys(data)) {
      const value = data[key];
      if (Array.isArray(value)) {
        data[key] = value.filter(item => !(item && item.ty === 'tm'));
        data[key].forEach(stripTrimPaths);
      } else if (value && typeof value === 'object') {
        stripTrimPaths(value);
      }
    }
  };
  const patchLottie = library => {
    if (!library || typeof library.loadAnimation !== 'function' || library.__kurumiTrimPatched) return;
    const loadAnimation = library.loadAnimation;
    library.loadAnimation = function(options) {
      if (options && options.animationData) {
        options = Object.assign({}, options, {
          animationData: JSON.parse(JSON.stringify(options.animationData))
        });
        stripTrimPaths(options.animationData);
      }
      return loadAnimation.call(this, options);
    };
    library.__kurumiTrimPatched = true;
  };
  const isLottieFactory = factory => {
    const source = String(factory);
    return source.includes('getNewSegment') && source.includes('loadAnimation');
  };

  // The animation library may already be cached, or arrive as a lazy chunk.
  const loadedChunks = chunks.slice();
  chunks.push([[Date.now()], {}, require => {
    for (const chunk of loadedChunks) {
      for (const key of Object.keys(chunk[1] || {})) {
        if (!isLottieFactory(chunk[1][key])) continue;
        const library = require(key);
        patchLottie(library);
        patchLottie(library && library.default);
      }
    }
  }]);
  const push = chunks.push;
  chunks.push = function(chunk) {
    for (const key of Object.keys(chunk[1] || {})) {
      const factory = chunk[1][key];
      if (!isLottieFactory(factory)) continue;
      chunk[1][key] = function(module, exports, require) {
        const result = factory.apply(this, arguments);
        patchLottie(module.exports);
        patchLottie(module.exports && module.exports.default);
        return result;
      };
    }
    return push.apply(this, arguments);
  };
  window.__kurumiDuckAiCompatibility = true;
})()
`;
