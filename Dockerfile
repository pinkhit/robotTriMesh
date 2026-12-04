FROM ros:jazzy-ros-base

WORKDIR /workspace

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN apt-get update && apt-get install -y \
    git \
    python3-pytest \
    python3-venv \
    && rm -rf /var/lib/apt/lists/*

ENV VIRTUAL_ENV=/opt/robot-mesh-venv
RUN python3 -m venv --system-site-packages "$VIRTUAL_ENV"
ENV PATH="$VIRTUAL_ENV/bin:$PATH"

COPY requirements.txt /tmp/robot-mesh-requirements.txt
RUN python3 -m pip install --no-cache-dir -r /tmp/robot-mesh-requirements.txt \
    && bash -c 'source /opt/ros/jazzy/setup.bash && python3 -c "import pydantic, rclpy"'

RUN echo "source /opt/ros/jazzy/setup.bash" \
    >> /root/.bashrc

COPY . .
