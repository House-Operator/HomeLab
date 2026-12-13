// Jellyfin's Live TV entry (sidebar, home tile) opens "#/livetv?collectionType=livetv", i.e. the first tab (On Now). Open Channels
// (tab 2) instead whenever the link carries no tab of its own; links with an explicit tab (the tab bar, bookmarks) are left alone.
// Injected into the web client's index.html by the web-icons init container (templates/jellyfin.yaml).
(function () {
  var CHANNELS_TAB = 2;
  function openChannels() {
    var m = /^#\/livetv(\.html)?(?:\?(.*))?$/.exec(window.location.hash);
    if (!m) return;
    var query = m[2] || "";
    if (/(^|&)tab=/.test(query)) return;
    // replace: the back button must not bounce between the two addresses
    window.location.replace("#/livetv" + (m[1] || "") + "?" + (query ? query + "&" : "") + "tab=" + CHANNELS_TAB);
  }
  openChannels();
  window.addEventListener("hashchange", openChannels);
})();
