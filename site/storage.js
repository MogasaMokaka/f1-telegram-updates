/**
 * Storage helpers with graceful fallback:
 * - Settings: Telegram CloudStorage (6.9+) -> DeviceStorage (9.0+) -> localStorage
 * - Offline JSON cache: Telegram DeviceStorage (9.0+) -> localStorage
 */

const tg = window.Telegram?.WebApp;

function hasCloudStorage() {
  return Boolean(tg?.CloudStorage && tg.isVersionAtLeast?.("6.9"));
}

function hasDeviceStorage() {
  return Boolean(tg?.DeviceStorage && tg.isVersionAtLeast?.("9.0"));
}

export function cloudGet(key) {
  return new Promise((resolve) => {
    if (hasCloudStorage()) {
      try {
        tg.CloudStorage.getItem(key, (err, val) => {
          if (!err && val) return resolve(val);
          resolve(deviceGetSync(key));
        });
        return;
      } catch {
        // fall through
      }
    }
    deviceGet(key).then(resolve);
  });
}

export function cloudSet(key, value) {
  const str = String(value);
  try {
    localStorage.setItem(key, str);
  } catch {
    // ignore
  }
  if (hasDeviceStorage()) {
    try {
      tg.DeviceStorage.setItem(key, str);
    } catch {
      // ignore
    }
  }
  if (hasCloudStorage()) {
    try {
      tg.CloudStorage.setItem(key, str);
    } catch {
      // ignore
    }
  }
}

export function deviceGetSync(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function deviceGet(key) {
  return new Promise((resolve) => {
    if (hasDeviceStorage()) {
      try {
        tg.DeviceStorage.getItem(key, (err, val) => {
          if (!err && val) return resolve(val);
          resolve(deviceGetSync(key));
        });
        return;
      } catch {
        // fall through
      }
    }
    resolve(deviceGetSync(key));
  });
}

export function deviceSet(key, value) {
  const str = String(value);
  try {
    localStorage.setItem(key, str);
  } catch {
    // ignore
  }
  if (hasDeviceStorage()) {
    try {
      tg.DeviceStorage.setItem(key, str);
    } catch {
      // ignore
    }
  }
}
