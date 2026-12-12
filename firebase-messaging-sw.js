importScripts('https://www.gstatic.com/firebasejs/10.14.1/firebase-app-compat.js');
importScripts('https://www.gstatic.com/firebasejs/10.14.1/firebase-messaging-compat.js');

firebase.initializeApp({
  apiKey: "AIzaSyA6xvV5z0xY_eAf87Xf0dPDz2MBnro3o50",
  authDomain: "coindcx-scanner-9d1d7.firebaseapp.com",
  projectId: "coindcx-scanner-9d1d7",
  storageBucket: "coindcx-scanner-9d1d7.firebasestorage.app",
  messagingSenderId: "165315810805",
  appId: "1:165315810805:web:00d1521fe4e264dd717cbc"
});

const messaging = firebase.messaging();

messaging.onBackgroundMessage((payload) => {
  const title = payload.data?.title || "CoinDCX Breakout Alert";

  const options = {
    body: payload.data?.body || "New futures breakout detected!",
    data: {
      url: payload.data?.url || "https://coindcx.com/"
    }
  };

  self.registration.showNotification(title, options);
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();

  const url = event.notification.data?.url || "https://coindcx.com/";

  event.waitUntil(
    clients.openWindow(url)
  );
});
