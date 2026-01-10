# Use the tiny Python 13 version (~50MB)
FROM python:3.13-alpine

# Set the folder where code lives inside the "container"
WORKDIR /app

# Copy ingredients list and install them
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy your actual code
COPY . .

# Run your specific filename
CMD ["python", "weather_app.py"]