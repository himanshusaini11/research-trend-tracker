<template>
  <div class="modernist">
    <div class="dialog-backdrop" @click.self="$emit('close')">
      <div class="dialog">
        <div style="display: flex; justify-content: space-between; align-items: center">
          <h4 class="dialog-title" style="margin: 0">{{ isRegister ? 'Create account' : 'Sign in' }}</h4>
          <button class="btn btn-icon" @click="$emit('close')">×</button>
        </div>

        <form @submit.prevent="submit" style="display: contents">
          <div class="field">
            <label>Email</label>
            <input v-model="email" class="input" type="email" autocomplete="email" />
          </div>
          <div class="field">
            <label>Password</label>
            <input
              v-model="password" class="input" type="password"
              :autocomplete="isRegister ? 'new-password' : 'current-password'"
            />
          </div>

          <p v-if="errorMsg" style="color: var(--mn-color-accent-700); font-size: 13px; margin: 0">
            {{ errorMsg }}
          </p>

          <button type="submit" class="btn btn-primary btn-block" :disabled="loading">
            {{ loading ? 'Please wait…' : (isRegister ? 'Create account' : 'Sign in') }}
          </button>
        </form>

        <p style="text-align: center; font-size: 13px; margin: 0">
          <a href="#" @click.prevent="toggle">
            {{ isRegister ? 'Already have an account? Sign in' : "Don't have an account? Register" }}
          </a>
        </p>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'

// The API enforces the same two limits, in app/core/config.py.
const MIN_PASSWORD_CHARACTERS = 12
const MAX_PASSWORD_BYTES      = 72

const emit   = defineEmits(['close'])
const router = useRouter()
const auth   = useAuthStore()

const email      = ref('')
const password   = ref('')
const errorMsg   = ref('')
const loading    = ref(false)
const isRegister = ref(false)

function toggle() {
  isRegister.value = !isRegister.value
  errorMsg.value   = ''
}

function newPasswordProblem(value) {
  if ([...value].length < MIN_PASSWORD_CHARACTERS) {
    return `Use a password of at least ${MIN_PASSWORD_CHARACTERS} characters.`
  }
  if (new TextEncoder().encode(value).length > MAX_PASSWORD_BYTES) {
    return `This password is too long. The limit is ${MAX_PASSWORD_BYTES} bytes: a plain letter or digit takes one, other characters take more.`
  }
  return ''
}

async function submit() {
  errorMsg.value = ''

  if (!email.value.trim() || !password.value.trim()) {
    errorMsg.value = 'Email and password are required.'
    return
  }

  // Only for a new account. Older accounts may have a shorter password.
  if (isRegister.value) {
    errorMsg.value = newPasswordProblem(password.value)
    if (errorMsg.value) return
  }

  loading.value = true
  try {
    const err = isRegister.value
      ? await auth.register(email.value, password.value)
      : await auth.login(email.value, password.value)

    if (err) {
      errorMsg.value = err
    } else {
      emit('close')
      router.push('/dashboard/graph')
    }
  } finally {
    loading.value = false
  }
}
</script>
