// The "default screen" of a library (Live TV: On Now / Guide / Channels / ...) is read by the web client from the browser's
// localStorage ("<userId>-landing-<library>"), while arr-bootstrap can only set the user's display preferences on the server
// (bootstrap.jellyfin.landing). This copies every server-side "landing-*" preference into localStorage when the browser has none,
// so a fresh browser / private window / new login opens Live TV on Channels. A screen the user picks later is never overwritten
// (it is a present key). Injected into the web client's index.html by the web-icons init container (templates/jellyfin.yaml).
(function () {
  var done = {};
  function sync() {
    var api = window.ApiClient;
    var uid = api && api.getCurrentUserId && api.getCurrentUserId();
    if (!uid || done[uid]) return;
    done[uid] = true;
    Promise.resolve(api.getDisplayPreferences("usersettings", uid, "emby"))
      .then(function (prefs) {
        var custom = (prefs && prefs.CustomPrefs) || {};
        Object.keys(custom).forEach(function (name) {
          var key = uid + "-" + name;
          if (name.indexOf("landing-") === 0 && custom[name] && window.localStorage.getItem(key) === null) {
            window.localStorage.setItem(key, custom[name]);
          }
        });
      })
      .catch(function () {
        done[uid] = false; // retried on the next tick
      });
  }
  window.setInterval(sync, 1000); // returns at once when there is nothing to do
})();
