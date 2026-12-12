FROM node:22-alpine

WORKDIR /app

COPY package*.json ./

RUN npm ci --omit=dev

COPY src ./src

# Version of this image; logged with every line and in service_started events.
ARG APP_VERSION=1.0.0
ENV APP_VERSION=${APP_VERSION}

# Release defect switch (only set for deliberately faulty demo images).
ARG RELEASE_DEFECT=""
ENV RELEASE_DEFECT=${RELEASE_DEFECT}

USER node

EXPOSE 3003

CMD ["node", "src/server.js"]
