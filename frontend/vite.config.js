import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  base: '/static/',
  build: {
    outDir: '../web',
    emptyOutDir: false,
    assetsDir: 'assets'
  },
  server: {
    proxy: {
      '/auth': 'http://localhost:8000',
      '/itineraries': 'http://localhost:8000',
      '/eateries': 'http://localhost:8000',
      '/shared': 'http://localhost:8000',
      '/geocode': 'http://localhost:8000',
      '/places': 'http://localhost:8000',
      '/risk': 'http://localhost:8000',
      '/user-lists': 'http://localhost:8000',
      '/admin': 'http://localhost:8000',
      '/health': 'http://localhost:8000'
    }
  }
})
