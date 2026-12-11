import { createContext, useContext } from 'react'
import type { Me } from './types'

/** The signed-in user, provided by App. Pages rendered without it (tests) behave as before. */
export const UserContext = createContext<Me | null>(null)

/** False only for a viewer: the backend refuses their writes ("This needs the engineer role."),
 *  so the forms that would be refused are not offered. */
export function useCanWrite(): boolean {
  const user = useContext(UserContext)
  return user?.role !== 'viewer'
}
