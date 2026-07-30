import axios from 'axios';
export const api = axios.create({ baseURL: '/api', timeout: 20000 });
api.interceptors.request.use((config) => {
    const token = localStorage.getItem('kydw_token');
    if (token)
        config.headers.Authorization = `Bearer ${token}`;
    return config;
});
api.interceptors.response.use((response) => response, (error) => {
    if (error.response?.status === 401) {
        localStorage.removeItem('kydw_token');
        window.dispatchEvent(new Event('kydw-auth-expired'));
    }
    return Promise.reject(error);
});
