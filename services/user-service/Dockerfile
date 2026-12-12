FROM node:22-alpine

WORKDIR /app

COPY package*.json ./

RUN npm ci --omit=dev

COPY src ./src

# Version of this image; logged with every line and in service_started events.
ARG APP_VERSION=1.0.0
ENV APP_VERSION=${APP_VERSION}

USER node

EXPOSE 3001

CMD ["node", "src/server.js"]
