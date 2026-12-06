//! `agent_opaque`: the repository's own minimal Python binding of `opaque-ke` 4 (04-crypto.md sections 1 and 4.17,
//! ADR-563 section 11.1). It exposes exactly the client and server steps of OPAQUE-3DH (RFC 9807) that the profile
//! needs, with the cipher suite of section 4.17: OPRF ristretto255-SHA512, key exchange 3DH over ristretto255 with
//! SHA-512, and the KSF Argon2id (version 0x13, 65536 KiB, 3 passes, 4 lanes, 16 zero salt bytes, 64 output bytes).
//!
//! Every value crosses as `bytes`: the wire messages and the states in the serialisation of `opaque-ke`, the
//! identities as given (UTF-8 text), the context empty. The profile around it (identities, handles, wire lengths, the
//! mapping to error codes) lives in `agent_hub.crypto.opaque`, the only caller. Errors are `ValueError("login_failed")`
//! for a failed login (a wrong password, an unknown identity, a wrong `KE3`) and `ValueError("header_invalid")` for
//! everything else (a malformed message, state or setup). A `seed` makes a step deterministic (ChaCha20 from the 32
//! bytes); it exists only for the test vectors, and without it the randomness comes from the operating system.

use argon2::{Algorithm, Argon2, Params, Version};
use opaque_ke::errors::ProtocolError;
use opaque_ke::ksf::Ksf;
use opaque_ke::{
    CipherSuite, ClientLogin, ClientLoginFinishParameters, ClientRegistration, ClientRegistrationFinishParameters,
    CredentialFinalization, CredentialRequest, CredentialResponse, Identifiers, RegistrationRequest,
    RegistrationResponse, RegistrationUpload, Ristretto255, ServerLogin, ServerLoginParameters, ServerRegistration,
    ServerSetup, TripleDh,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyBytes;
use rand_chacha::ChaCha20Rng;
use rand_core::{OsRng, RngCore, SeedableRng};
use sha2::Sha512;

/// The cipher suite of 04-crypto.md section 4.17.
struct Suite;

impl CipherSuite for Suite {
    type OprfCs = Ristretto255;
    type KeyExchange = TripleDh<Ristretto255, Sha512>;
    type Ksf = Argon2<'static>;
}

const ARGON2_MEMORY_KIB: u32 = 65536;
const ARGON2_PASSES: u32 = 3;
const ARGON2_LANES: u32 = 4;
const KSF_OUTPUT_BYTES: usize = 64;

/// The KSF of the profile; `opaque-ke` hashes with 16 zero salt bytes and the output length of the hash (64).
fn ksf() -> Argon2<'static> {
    let params = Params::new(ARGON2_MEMORY_KIB, ARGON2_PASSES, ARGON2_LANES, Some(KSF_OUTPUT_BYTES))
        .expect("the Argon2id parameters of the profile are valid");
    Argon2::new(Algorithm::Argon2id, Version::V0x13, params)
}

fn invalid() -> PyErr {
    PyValueError::new_err("header_invalid")
}

fn protocol(error: ProtocolError) -> PyErr {
    match error {
        ProtocolError::InvalidLoginError => PyValueError::new_err("login_failed"),
        _ => invalid(),
    }
}

fn rng(seed: Option<&[u8]>) -> PyResult<ChaCha20Rng> {
    let mut fixed = [0u8; 32];
    match seed {
        Some(bytes) if bytes.len() == fixed.len() => fixed.copy_from_slice(bytes),
        Some(_) => return Err(invalid()),
        None => OsRng.fill_bytes(&mut fixed),
    }
    Ok(ChaCha20Rng::from_seed(fixed))
}

fn identifiers<'a>(client: &'a [u8], server: &'a [u8]) -> Identifiers<'a> {
    Identifiers { client: Some(client), server: Some(server) }
}

fn setup_of(setup: &[u8]) -> PyResult<ServerSetup<Suite>> {
    ServerSetup::<Suite>::deserialize(setup).map_err(protocol)
}

fn out<'py>(py: Python<'py>, bytes: &[u8]) -> Bound<'py, PyBytes> {
    PyBytes::new(py, bytes)
}

/// A new serialised server setup (OPRF seed, key-exchange key pair, fake key pair).
#[pyfunction]
#[pyo3(signature = (seed=None))]
fn server_setup<'py>(py: Python<'py>, seed: Option<&[u8]>) -> PyResult<Bound<'py, PyBytes>> {
    let setup = ServerSetup::<Suite>::new(&mut rng(seed)?);
    Ok(out(py, &setup.serialize()))
}

/// The 32-byte key-exchange public key of a server setup.
#[pyfunction]
fn server_public_key<'py>(py: Python<'py>, setup: &[u8]) -> PyResult<Bound<'py, PyBytes>> {
    Ok(out(py, &setup_of(setup)?.keypair().public().serialize()))
}

/// The registration response to a registration request (deterministic under the setup and the identifier).
#[pyfunction]
fn server_registration<'py>(
    py: Python<'py>,
    setup: &[u8],
    request: &[u8],
    credential_identifier: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    let request = RegistrationRequest::<Suite>::deserialize(request).map_err(protocol)?;
    let started =
        ServerRegistration::<Suite>::start(&setup_of(setup)?, request, credential_identifier).map_err(protocol)?;
    Ok(out(py, &started.message.serialize()))
}

/// `(state, KE2)` of a server login; without a record the fake answer of RFC 9807 section 10.9.
#[pyfunction]
#[pyo3(signature = (setup, record, ke1, credential_identifier, client_identity, server_identity, seed=None))]
#[allow(clippy::too_many_arguments)]
fn server_login_start<'py>(
    py: Python<'py>,
    setup: &[u8],
    record: Option<&[u8]>,
    ke1: &[u8],
    credential_identifier: &[u8],
    client_identity: &[u8],
    server_identity: &[u8],
    seed: Option<&[u8]>,
) -> PyResult<(Bound<'py, PyBytes>, Bound<'py, PyBytes>)> {
    let setup = setup_of(setup)?;
    let record = match record {
        Some(bytes) => {
            let upload = RegistrationUpload::<Suite>::deserialize(bytes).map_err(protocol)?;
            Some(ServerRegistration::<Suite>::finish(upload))
        }
        None => None,
    };
    let request = CredentialRequest::<Suite>::deserialize(ke1).map_err(protocol)?;
    let parameters =
        ServerLoginParameters { context: None, identifiers: identifiers(client_identity, server_identity) };
    let started =
        ServerLogin::start(&mut rng(seed)?, &setup, record, request, credential_identifier, parameters)
            .map_err(protocol)?;
    Ok((out(py, &started.state.serialize()), out(py, &started.message.serialize())))
}

/// The 64-byte session key of a server login; a wrong `KE3` is `login_failed`.
#[pyfunction]
fn server_login_finish<'py>(
    py: Python<'py>,
    state: &[u8],
    ke3: &[u8],
    client_identity: &[u8],
    server_identity: &[u8],
) -> PyResult<Bound<'py, PyBytes>> {
    let state = ServerLogin::<Suite>::deserialize(state).map_err(protocol)?;
    let finalization = CredentialFinalization::<Suite>::deserialize(ke3).map_err(protocol)?;
    let parameters =
        ServerLoginParameters { context: None, identifiers: identifiers(client_identity, server_identity) };
    let finished = state.finish(finalization, parameters).map_err(protocol)?;
    Ok(out(py, &finished.session_key))
}

/// `(state, registration request)` of a client registration.
#[pyfunction]
#[pyo3(signature = (password, seed=None))]
fn client_registration_start<'py>(
    py: Python<'py>,
    password: &[u8],
    seed: Option<&[u8]>,
) -> PyResult<(Bound<'py, PyBytes>, Bound<'py, PyBytes>)> {
    let started = ClientRegistration::<Suite>::start(&mut rng(seed)?, password).map_err(protocol)?;
    Ok((out(py, &started.state.serialize()), out(py, &started.message.serialize())))
}

/// `(record, export key)` of a client registration.
#[pyfunction]
#[pyo3(signature = (state, password, response, client_identity, server_identity, seed=None))]
fn client_registration_finish<'py>(
    py: Python<'py>,
    state: &[u8],
    password: &[u8],
    response: &[u8],
    client_identity: &[u8],
    server_identity: &[u8],
    seed: Option<&[u8]>,
) -> PyResult<(Bound<'py, PyBytes>, Bound<'py, PyBytes>)> {
    let state = ClientRegistration::<Suite>::deserialize(state).map_err(protocol)?;
    let response = RegistrationResponse::<Suite>::deserialize(response).map_err(protocol)?;
    let stretch = ksf();
    let parameters =
        ClientRegistrationFinishParameters::new(identifiers(client_identity, server_identity), Some(&stretch));
    let finished = state.finish(&mut rng(seed)?, password, response, parameters).map_err(protocol)?;
    Ok((out(py, &finished.message.serialize()), out(py, &finished.export_key)))
}

/// `(state, KE1)` of a client login.
#[pyfunction]
#[pyo3(signature = (password, seed=None))]
fn client_login_start<'py>(
    py: Python<'py>,
    password: &[u8],
    seed: Option<&[u8]>,
) -> PyResult<(Bound<'py, PyBytes>, Bound<'py, PyBytes>)> {
    let started = ClientLogin::<Suite>::start(&mut rng(seed)?, password).map_err(protocol)?;
    Ok((out(py, &started.state.serialize()), out(py, &started.message.serialize())))
}

/// `(KE3, session key, export key)` of a client login; a wrong password or a fake answer is `login_failed`.
#[pyfunction]
fn client_login_finish<'py>(
    py: Python<'py>,
    state: &[u8],
    password: &[u8],
    ke2: &[u8],
    client_identity: &[u8],
    server_identity: &[u8],
) -> PyResult<(Bound<'py, PyBytes>, Bound<'py, PyBytes>, Bound<'py, PyBytes>)> {
    let state = ClientLogin::<Suite>::deserialize(state).map_err(protocol)?;
    let response = CredentialResponse::<Suite>::deserialize(ke2).map_err(protocol)?;
    let stretch = ksf();
    let parameters =
        ClientLoginFinishParameters::new(None, identifiers(client_identity, server_identity), Some(&stretch));
    // 3DH draws no randomness in the client's last step (`opaque-ke` passes the generator on for other exchanges)
    let finished = state.finish(&mut rng(None)?, password, response, parameters).map_err(protocol)?;
    Ok((
        out(py, &finished.message.serialize()),
        out(py, &finished.session_key),
        out(py, &finished.export_key),
    ))
}

/// The 64-byte KSF output for a 64-byte input, as the protocol computes it (for the cross-check of the vectors).
#[pyfunction]
fn ksf_hash<'py>(py: Python<'py>, input: &[u8]) -> PyResult<Bound<'py, PyBytes>> {
    if input.len() != KSF_OUTPUT_BYTES {
        return Err(invalid());
    }
    let mut block = opaque_ke::generic_array::GenericArray::<u8, opaque_ke::generic_array::typenum::U64>::default();
    block.copy_from_slice(input);
    // Argon2id fails only for parameters or lengths outside its limits; the profile's are fixed and valid (as in `ksf`)
    let hashed = ksf().hash(block).expect("Argon2id of the profile hashes every 64-byte input");
    Ok(out(py, &hashed))
}

#[pymodule]
fn agent_opaque(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(server_setup, module)?)?;
    module.add_function(wrap_pyfunction!(server_public_key, module)?)?;
    module.add_function(wrap_pyfunction!(server_registration, module)?)?;
    module.add_function(wrap_pyfunction!(server_login_start, module)?)?;
    module.add_function(wrap_pyfunction!(server_login_finish, module)?)?;
    module.add_function(wrap_pyfunction!(client_registration_start, module)?)?;
    module.add_function(wrap_pyfunction!(client_registration_finish, module)?)?;
    module.add_function(wrap_pyfunction!(client_login_start, module)?)?;
    module.add_function(wrap_pyfunction!(client_login_finish, module)?)?;
    module.add_function(wrap_pyfunction!(ksf_hash, module)?)?;
    Ok(())
}
