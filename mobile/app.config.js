const fs = require('fs');
const path = require('path');
const config = require('./app.json');

const localGoogleServicesFile = path.join(__dirname, 'google-services.json');
const googleServicesFile = process.env.GOOGLE_SERVICES_JSON
  ?? (fs.existsSync(localGoogleServicesFile) ? localGoogleServicesFile : undefined);

if (googleServicesFile) {
  config.expo.android.googleServicesFile = googleServicesFile;
}

module.exports = config;
