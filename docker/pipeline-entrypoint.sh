#!/bin/sh
# Spark(Hadoop)는 실행 사용자의 이름을 못 찾으면 시작하지 못한다.
# 서버 폴더의 주인에 맞춰 아무 UID로나 실행할 수 있게, 이름이 없으면 등록한다.
if ! getent passwd "$(id -u)" >/dev/null; then
  echo "app:x:$(id -u):$(id -g):app:$HOME:/bin/bash" >> /etc/passwd
fi
exec "$@"
