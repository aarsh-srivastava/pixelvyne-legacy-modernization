import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import App from '../App'
import { api, ApiError } from '../api'

afterEach(() => { vi.restoreAllMocks(); window.location.hash = '' })

it('asks to sign in when there is no session, then shows the projects', async () => {
  vi.spyOn(api, 'me').mockRejectedValue(new ApiError(401, 'Sign in first.'))
  const login = vi.spyOn(api, 'login').mockResolvedValue({ email: 'a@example.com', name: 'Aarsh', role: 'admin', auth_enabled: true })
  vi.spyOn(api, 'listProjects').mockResolvedValue([])
  render(<App />)
  await userEvent.type(await screen.findByLabelText('Email'), 'a@example.com')
  await userEvent.type(screen.getByLabelText('Password'), 'correct horse battery')
  await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
  expect(login).toHaveBeenCalledWith('a@example.com', 'correct horse battery')
  expect(await screen.findByRole('heading', { name: 'Projects' })).toBeInTheDocument()
  expect(screen.getByText('Aarsh · admin')).toBeInTheDocument()
  expect(screen.getByRole('link', { name: 'Audit' })).toBeInTheDocument()
})

it('shows the refusal and clears the password on a wrong sign-in', async () => {
  vi.spyOn(api, 'me').mockRejectedValue(new ApiError(401, 'Sign in first.'))
  vi.spyOn(api, 'login').mockRejectedValue(new ApiError(401, 'The email or password is wrong, or the account is locked for a while.'))
  render(<App />)
  await userEvent.type(await screen.findByLabelText('Email'), 'a@example.com')
  await userEvent.type(screen.getByLabelText('Password'), 'nope nope nope')
  await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('email or password is wrong')
  expect(screen.getByLabelText('Password')).toHaveValue('')
})

it('says local mode when logins are off and offers no sign-out or admin pages', async () => {
  vi.spyOn(api, 'me').mockResolvedValue({ email: 'local-developer', name: 'Local developer', role: 'admin', auth_enabled: false })
  vi.spyOn(api, 'listProjects').mockResolvedValue([])
  render(<App />)
  expect(await screen.findByText('local mode: no sign-in')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Sign out' })).toBeNull()
  expect(screen.queryByRole('link', { name: 'Users' })).toBeNull()
})

it('returns to the sign-in screen when a session ends mid-use', async () => {
  vi.spyOn(api, 'me').mockResolvedValue({ email: 'e@example.com', name: 'Eng', role: 'engineer', auth_enabled: true })
  vi.spyOn(api, 'listProjects').mockResolvedValue([])
  render(<App />)
  await screen.findByRole('heading', { name: 'Projects' })
  window.dispatchEvent(new Event('pv-signed-out'))
  expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument()
})
