/* LittleYears offline logging.
 *
 * Opt-in per device. When enabled, quick log taps made without a connection
 * are kept in IndexedDB on this device and sent to the server when the
 * connection returns. Nothing is reported as saved until the server
 * acknowledges it; changes the server will not apply automatically are
 * listed on the "Review offline changes" page.
 *
 * Stored on the device: pending operations, a random device id, and the
 * first names and ids of the children shown on Today (so the offline page
 * can offer quick log buttons). Everything is removed on logout, when
 * offline logging is turned off, or when a different user signs in. */
(function () {
  "use strict";

  var DB_NAME = "littleyears";
  var STORE = "ops";
  var KEY_ENABLED = "ly-offline-user";
  var KEY_DEVICE = "ly-device-id";
  var KEY_CHILDREN = "ly-offline-children";
  var PUSH_URL = "/api/v2/sync/push/";
  var REVIEW_URL = "/sync/review/";
  var syncing = false;

  function currentUser() {
    return document.body ? document.body.getAttribute("data-ly-user") : null;
  }

  function uuid() {
    if (window.crypto && window.crypto.randomUUID) {
      return window.crypto.randomUUID();
    }
    var bytes = new Uint8Array(16);
    window.crypto.getRandomValues(bytes);
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    var hex = Array.prototype.map
      .call(bytes, function (b) {
        return ("0" + b.toString(16)).slice(-2);
      })
      .join("");
    return (
      hex.slice(0, 8) +
      "-" +
      hex.slice(8, 12) +
      "-" +
      hex.slice(12, 16) +
      "-" +
      hex.slice(16, 20) +
      "-" +
      hex.slice(20)
    );
  }

  function deviceId() {
    var id = localStorage.getItem(KEY_DEVICE);
    if (!id) {
      id = uuid();
      localStorage.setItem(KEY_DEVICE, id);
    }
    return id;
  }

  function enabledUser() {
    try {
      return localStorage.getItem(KEY_ENABLED);
    } catch (e) {
      return null;
    }
  }

  function isEnabled() {
    var user = currentUser();
    var enabled = enabledUser();
    return !!enabled && (!user || enabled === user) && !!window.indexedDB;
  }

  function openDb() {
    return new Promise(function (resolve, reject) {
      var request = indexedDB.open(DB_NAME, 1);
      request.onupgradeneeded = function () {
        request.result.createObjectStore(STORE, { keyPath: "op_id" });
      };
      request.onsuccess = function () {
        resolve(request.result);
      };
      request.onerror = function () {
        reject(request.error);
      };
    });
  }

  function withStore(mode, fn) {
    return openDb().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction(STORE, mode);
        var result = fn(tx.objectStore(STORE));
        tx.oncomplete = function () {
          db.close();
          resolve(
            result && result.result !== undefined ? result.result : result,
          );
        };
        tx.onerror = function () {
          db.close();
          reject(tx.error);
        };
      });
    });
  }

  function allOps() {
    return withStore("readonly", function (store) {
      return store.getAll();
    }).then(function (ops) {
      return (ops || []).sort(function (a, b) {
        return a.client_time < b.client_time ? -1 : 1;
      });
    });
  }

  function putOp(op) {
    return withStore("readwrite", function (store) {
      store.put(op);
    });
  }

  function deleteOp(id) {
    return withStore("readwrite", function (store) {
      store.delete(id);
    });
  }

  function clearAll() {
    try {
      localStorage.removeItem(KEY_ENABLED);
      localStorage.removeItem(KEY_CHILDREN);
    } catch (e) {
      /* storage unavailable */
    }
    if (!window.indexedDB) return Promise.resolve();
    return new Promise(function (resolve) {
      var request = indexedDB.deleteDatabase(DB_NAME);
      request.onsuccess =
        request.onerror =
        request.onblocked =
          function () {
            resolve();
          };
    });
  }

  function csrfToken() {
    var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    if (match) return decodeURIComponent(match[1]);
    var input = document.querySelector("input[name=csrfmiddlewaretoken]");
    return input ? input.value : "";
  }

  function setStatus(state, text, link) {
    var nodes = document.querySelectorAll("[data-ly-sync-status]");
    Array.prototype.forEach.call(nodes, function (node) {
      node.hidden = !text;
      node.setAttribute("data-state", state);
      node.textContent = text || "";
      if (link) {
        var a = document.createElement("a");
        a.href = link.href;
        a.textContent = link.text;
        node.appendChild(document.createTextNode(" "));
        node.appendChild(a);
      }
    });
  }

  function refreshStatus() {
    if (!isEnabled()) {
      setStatus("off", "");
      return Promise.resolve();
    }
    return allOps().then(function (ops) {
      var pending = ops.filter(function (o) {
        return o.state === "pending";
      }).length;
      var review = ops.filter(function (o) {
        return o.state === "conflict" || o.state === "rejected";
      }).length;
      if (review) {
        setStatus("conflict", review + " offline change(s) need review.", {
          href: REVIEW_URL,
          text: "Review",
        });
      } else if (pending) {
        setStatus(
          navigator.onLine ? "pending" : "offline",
          (navigator.onLine ? "Syncing " : "Offline · ") +
            pending +
            " saved on this device, not yet synced.",
        );
      } else if (!navigator.onLine) {
        setStatus(
          "offline",
          "Offline. Quick log entries will be kept on this device.",
        );
      } else {
        setStatus("synced", "Synced");
      }
    });
  }

  function push() {
    if (syncing || !isEnabled() || !navigator.onLine) {
      return Promise.resolve();
    }
    syncing = true;
    return allOps()
      .then(function (ops) {
        var pending = ops.filter(function (o) {
          return o.state === "pending";
        });
        if (!pending.length) return null;
        var body = {
          device_id: deviceId(),
          sent_at: new Date().toISOString(),
          operations: pending.slice(0, 100).map(function (o) {
            return {
              op_id: o.op_id,
              type: o.type,
              resource: o.resource,
              resource_id: o.resource_id,
              base_version: o.base_version,
              data: o.data,
              client_time: o.client_time,
            };
          }),
        };
        return fetch(PUSH_URL, {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": csrfToken(),
          },
          body: JSON.stringify(body),
        }).then(function (response) {
          if (response.status === 401 || response.status === 403) {
            setStatus("conflict", "Sign in again to sync this device.");
            return null;
          }
          if (!response.ok) return null;
          return response.json().then(function (result) {
            var byId = {};
            pending.forEach(function (o) {
              byId[o.op_id] = o;
            });
            return Promise.all(
              (result.results || []).map(function (outcome) {
                var op = byId[outcome.op_id];
                if (!op) return null;
                var status = outcome.status;
                if (status === "duplicate")
                  status = outcome.original_status || "applied";
                if (status === "applied") return deleteOp(op.op_id);
                op.state = status === "conflict" ? "conflict" : "rejected";
                op.outcome = outcome;
                return putOp(op);
              }),
            );
          });
        });
      })
      .catch(function () {
        /* Still offline or the server is unreachable: try again later. */
      })
      .then(function () {
        syncing = false;
        return refreshStatus();
      });
  }

  function enqueue(op) {
    op.op_id = uuid();
    op.client_time = new Date().toISOString();
    op.state = "pending";
    op.user = currentUser();
    return putOp(op).then(refreshStatus);
  }

  /* Build an operation from a quick log button, mirroring the server's
   * QuickLog view. */
  function quickLogOp(form, button) {
    var action = button.value;
    var child = parseInt(form.querySelector("[name=child]").value, 10);
    var ago = parseInt(
      (form.querySelector("[name=ago]") || {}).value || "0",
      10,
    );
    var when = new Date(Date.now() - ago * 60000).toISOString();
    if (action.indexOf("diaper_") === 0) {
      return {
        type: "create",
        resource: "diaperchange",
        label: button.getAttribute("data-ly-label"),
        data: {
          child: child,
          time: when,
          wet: action === "diaper_wet" || action === "diaper_both",
          solid: action === "diaper_solid" || action === "diaper_both",
        },
      };
    }
    if (action.indexOf("timer_") === 0) {
      return {
        type: "create",
        resource: "timer",
        label: button.getAttribute("data-ly-label"),
        data: {
          child: child,
          name: button.getAttribute("data-ly-timer-name"),
          start: when,
        },
      };
    }
    return null;
  }

  function attachQuickLog(form) {
    form.addEventListener("submit", function (event) {
      if (!isEnabled()) return;
      var button = event.submitter;
      if (!button || !button.value) return;
      var op = quickLogOp(form, button);
      if (!op) return;
      event.preventDefault();
      var data = new FormData(form);
      data.set("action", button.value);
      button.disabled = true;
      fetch(form.action, {
        method: "POST",
        body: data,
        credentials: "same-origin",
      })
        .then(function (response) {
          window.location.href = response.url;
        })
        .catch(function () {
          return enqueue(op).then(function () {
            button.disabled = false;
            setStatus(
              "offline",
              op.label +
                " saved on this device. It will sync when you are back online.",
            );
          });
        });
    });
  }

  function rememberChildren() {
    var node = document.getElementById("ly-offline-children");
    if (!node || !isEnabled()) return;
    try {
      localStorage.setItem(KEY_CHILDREN, node.textContent);
    } catch (e) {
      /* storage full or unavailable */
    }
  }

  function renderOfflinePage() {
    var container = document.querySelector("[data-ly-offline-children]");
    if (!container || !isEnabled()) return;
    var children = [];
    try {
      children = JSON.parse(localStorage.getItem(KEY_CHILDREN) || "[]");
    } catch (e) {
      children = [];
    }
    if (!children.length) return;
    container.parentNode.hidden = false;
    children.forEach(function (child) {
      var group = document.createElement("div");
      group.className = "mb-3";
      var title = document.createElement("div");
      title.className = "fw-semibold mb-2";
      title.textContent = child.name;
      group.appendChild(title);
      [
        ["Wet diaper", true, false],
        ["Dirty diaper", false, true],
      ].forEach(function (item) {
        var button = document.createElement("button");
        button.type = "button";
        button.className = "btn ly-quick-btn me-2 mb-2";
        button.textContent = item[0];
        button.addEventListener("click", function () {
          enqueue({
            type: "create",
            resource: "diaperchange",
            label: item[0],
            data: {
              child: child.id,
              time: new Date().toISOString(),
              wet: item[1],
              solid: item[2],
            },
          }).then(function () {
            setStatus(
              "offline",
              item[0] + " for " + child.name + " saved on this device.",
            );
          });
        });
        group.appendChild(button);
      });
      container.appendChild(group);
    });
  }

  function attachToggle(input) {
    var user = currentUser();
    var warning = document.querySelector("[data-ly-offline-warning]");
    input.checked = isEnabled();
    input.disabled = !window.indexedDB || !user;
    input.addEventListener("change", function () {
      if (input.checked) {
        localStorage.setItem(KEY_ENABLED, user);
        deviceId();
        refreshStatus();
        return;
      }
      allOps().then(function (ops) {
        var pending = ops.filter(function (o) {
          return o.state === "pending";
        }).length;
        if (pending && warning) {
          warning.hidden = false;
          warning.textContent =
            pending +
            " entries are not synced yet. Reconnect and wait for them to sync first.";
          input.checked = true;
          return;
        }
        clearAll().then(refreshStatus);
      });
    });
  }

  function attachLogout() {
    Array.prototype.forEach.call(
      document.querySelectorAll("form[action$='/logout/']"),
      function (form) {
        form.addEventListener("submit", function (event) {
          if (form.getAttribute("data-ly-cleared")) return;
          event.preventDefault();
          var finish = function () {
            clearAll().then(function () {
              form.setAttribute("data-ly-cleared", "1");
              form.submit();
            });
          };
          if (!window.indexedDB || !enabledUser()) {
            finish();
            return;
          }
          allOps()
            .then(function (ops) {
              var pending = ops.filter(function (o) {
                return o.state === "pending";
              }).length;
              if (
                !pending ||
                window.confirm(
                  pending +
                    " entries on this device have not synced and will be lost. Sign out anyway?",
                )
              ) {
                finish();
              }
            })
            .catch(finish);
        });
      },
    );
  }

  function init() {
    var user = currentUser();
    var owner = enabledUser();
    if (owner && user && owner !== user) {
      // Another person signed in on this device: never mix their data.
      clearAll();
    }
    Array.prototype.forEach.call(
      document.querySelectorAll("form[data-ly-offline-form='quick-log']"),
      attachQuickLog,
    );
    Array.prototype.forEach.call(
      document.querySelectorAll("[data-ly-offline-toggle]"),
      attachToggle,
    );
    attachLogout();
    rememberChildren();
    renderOfflinePage();
    refreshStatus().then(push);
    window.addEventListener("online", push);
    window.addEventListener("offline", refreshStatus);
    document.addEventListener("visibilitychange", function () {
      if (document.visibilityState === "visible") push();
    });
    window.setInterval(push, 60000);
    if ("serviceWorker" in navigator && window.isSecureContext) {
      navigator.serviceWorker
        .register("/sw.js", { scope: "/" })
        .catch(function () {
          /* Offline shell unavailable; the app still works online. */
        });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

  window.LittleYears = window.LittleYears || {};
  window.LittleYears.offline = {
    isEnabled: isEnabled,
    enqueue: enqueue,
    push: push,
    pending: allOps,
    clear: clearAll,
  };
})();
