import { BrowserRouter as Router, Routes, Route, Navigate } from 'react-router-dom'
import { useAuthStore } from './store/authStore'
import { useEffect, useState } from 'react'
import Login from './pages/Login'
import Dashboard from './pages/Dashboard'
import ComplaintList from './pages/Complaints/ComplaintList'
import ComplaintDetail from './pages/Complaints/ComplaintDetail'
import ComplaintCreate from './pages/Complaints/ComplaintCreate'
import ComplaintEdit from './pages/Complaints/ComplaintEdit'
import ComplaintProcess from './pages/Complaints/ComplaintProcess'
import ComplaintHistory from './pages/Complaints/ComplaintHistory'
import InstallerTasks from './pages/InstallerTasks'
import ShippingRegistryPage from './pages/ShippingRegistry'
import ShippingRegistryDetail from './pages/ShippingRegistryDetail'
import ReturnRegistryPage from './pages/ReturnRegistry'
import ManagerProduction from './pages/ManagerProduction'
import Notifications from './pages/Notifications'
import Users from './pages/Users'
import Offline from './pages/Offline'
import OrderList from './pages/Orders/OrderList'
import OrderDetail from './pages/Orders/OrderDetail'
import OrderHistory from './pages/Orders/OrderHistory'
import OrderCreate from './pages/Orders/OrderCreate'
import OrderEdit from './pages/Orders/OrderEdit'
import OrderReplaceKp from './pages/Orders/OrderReplaceKp'
import OrderAppendKp from './pages/Orders/OrderAppendKp'
import PrettyOfferPage from './pages/Orders/PrettyOfferPage'
import Workshop from './pages/Orders/Workshop'
import InstallationList from './pages/Installations/InstallationList'
import InstallationDetail from './pages/Installations/InstallationDetail'
import InstallationForm from './pages/Installations/InstallationForm'
import InstallersSchedule from './pages/Installations/InstallersSchedule'
import ClientActPage from './pages/Installations/ClientActPage'
import RatingsReport from './pages/Reports/RatingsReport'
import DesignerReport from './pages/Reports/DesignerReport'
import DesignerReportDetail from './pages/Reports/DesignerReportDetail'
import ServiceManagerReport from './pages/Reports/ServiceManagerReport'
import ReportsIndex from './pages/Reports/ReportsIndex'
import ManagementReport from './pages/Reports/ManagementReport'
import DesignersPage from './pages/Orders/DesignersPage'
import MeasurementList from './pages/Measurements/MeasurementList'
import MeasurementForm from './pages/Measurements/MeasurementForm'
import MeasurementBlankPrint from './pages/Measurements/MeasurementBlankPrint'
import ProtectedRoute from './components/common/ProtectedRoute'
import ComplaintsRoute from './components/common/ComplaintsRoute'
import Layout from './components/layout/Layout'

function App() {
  const { isAuthenticated, isLoading } = useAuthStore()
  const [isInitializing, setIsInitializing] = useState(true)

  useEffect(() => {
    // Даем время на инициализацию
    const timer = setTimeout(() => {
      setIsInitializing(false)
    }, 1000)

    return () => clearTimeout(timer)
  }, [])

  // Показываем загрузку во время инициализации.
  // ВАЖНО: уже вошедшего пользователя за этим экраном не держим. checkAuth() идёт
  // фоном, и при плохой связи он отвечает не сразу — раньше приложение всё это
  // время висело на «Загрузка приложения…», и офлайн-режим для замерщика просто
  // не начинался. Сессия сохранена локально, поэтому рисуем интерфейс сразу.
  if (isInitializing || (isLoading && !isAuthenticated)) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-gray-50">
        <div className="text-center">
          <div className="animate-spin rounded-full h-16 w-16 border-b-2 border-blue-600 mx-auto mb-4"></div>
          <h2 className="text-xl font-semibold text-gray-700 mb-2">Marketing Doors</h2>
          <p className="text-gray-500">Загрузка приложения...</p>
        </div>
      </div>
    )
  }

  return (
    <Router>
      <Routes>
        <Route path="/login" element={isAuthenticated ? <Navigate to="/dashboard" /> : <Login />} />
        {/* Подпись акта клиентом по ссылке из СМС — без входа */}
        <Route path="/m/:code" element={<ClientActPage />} />
        <Route
          path="/dashboard"
          element={
            <ProtectedRoute>
              <ComplaintsRoute><Layout>
                <Dashboard />
              </Layout></ComplaintsRoute>
            </ProtectedRoute>
          }
        />
        <Route
          path="/complaints"
          element={
            <ProtectedRoute>
              <ComplaintsRoute><Layout>
                <ComplaintList />
              </Layout></ComplaintsRoute>
            </ProtectedRoute>
          }
        />
        <Route
          path="/complaints/create"
          element={
            <ProtectedRoute>
              <ComplaintsRoute creationOnly><Layout>
                <ComplaintCreate />
              </Layout></ComplaintsRoute>
            </ProtectedRoute>
          }
        />
              <Route
                path="/complaints/:id"
                element={
                  <ProtectedRoute>
                    <ComplaintsRoute><Layout>
                      <ComplaintDetail />
                    </Layout></ComplaintsRoute>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/complaints/:id/edit"
                element={
                  <ProtectedRoute>
                    <ComplaintsRoute><Layout>
                      <ComplaintEdit />
                    </Layout></ComplaintsRoute>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/complaints/:id/process"
                element={
                  <ProtectedRoute>
                    <ComplaintsRoute><Layout>
                      <ComplaintProcess />
                    </Layout></ComplaintsRoute>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/complaints/:id/history"
                element={
                  <ProtectedRoute>
                    <ComplaintsRoute><Layout>
                      <ComplaintHistory />
                    </Layout></ComplaintsRoute>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/installer/planning"
                element={
                  <ProtectedRoute>
                    <ComplaintsRoute><Layout>
                      <InstallerTasks />
                    </Layout></ComplaintsRoute>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/shipping-registry"
                element={
                  <ProtectedRoute>
                    <ComplaintsRoute><Layout>
                      <ShippingRegistryPage />
                    </Layout></ComplaintsRoute>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/shipping-registry/:id"
                element={
                  <ProtectedRoute>
                    <ComplaintsRoute><Layout>
                      <ShippingRegistryDetail />
                    </Layout></ComplaintsRoute>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/return-registry"
                element={
                  <ProtectedRoute>
                    <ComplaintsRoute><Layout>
                      <ReturnRegistryPage />
                    </Layout></ComplaintsRoute>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/manager/production"
                element={
                  <ProtectedRoute>
                    <ComplaintsRoute><Layout>
                      <ManagerProduction />
                    </Layout></ComplaintsRoute>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/notifications"
                element={
                  <ProtectedRoute>
                    <ComplaintsRoute><Layout>
                      <Notifications />
                    </Layout></ComplaintsRoute>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/users"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <Users />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <OrderList />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/create"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <OrderCreate />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/installations"
                element={
                  <ProtectedRoute>
                    <Layout><InstallationList /></Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/installations/installers"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <InstallersSchedule />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/installations/new"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <InstallationForm />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/installations/:id"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <InstallationDetail />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/installations/:id/edit"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <InstallationForm />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/:id"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <OrderDetail />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/:id/history"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <OrderHistory />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/:id/edit"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <OrderEdit />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/:id/replace-kp"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <OrderReplaceKp />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/:id/add-kp"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <OrderAppendKp />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/:id/pretty-offer"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <PrettyOfferPage />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/designers"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <DesignersPage />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/reports"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <ReportsIndex />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/reports/management"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <ManagementReport />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/reports/service-managers"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <ServiceManagerReport />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/reports/ratings"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <RatingsReport />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/reports/designers"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <DesignerReport />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/orders/reports/designers/:id"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <DesignerReportDetail />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/workshop"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <Workshop />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/measurements"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <MeasurementList />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/measurements/:id"
                element={
                  <ProtectedRoute>
                    <Layout>
                      <MeasurementForm />
                    </Layout>
                  </ProtectedRoute>
                }
              />
              <Route
                path="/measurements/:id/print"
                element={
                  <ProtectedRoute>
                    <MeasurementBlankPrint />
                  </ProtectedRoute>
                }
              />
              <Route path="/offline" element={<Offline />} />
              <Route path="/" element={<Navigate to={isAuthenticated ? "/dashboard" : "/login"} />} />
      </Routes>
    </Router>
  )
}

export default App

