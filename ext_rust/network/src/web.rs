use crate::{pump, BatchWriter, Pipes, Wire, MAX_FRAME};
use futures_util::{stream::SplitSink, SinkExt, StreamExt};
use std::{future::ready, io};
use tokio::net::TcpStream;
use tokio_tungstenite::{
    client_async_tls_with_config,
    tungstenite::{client::IntoClientRequest, protocol::WebSocketConfig, Message},
    MaybeTlsStream, WebSocketStream,
};
use tokio_util::io::StreamReader;

type Web = WebSocketStream<MaybeTlsStream<TcpStream>>;
pub(crate) enum Socket {
    Tcp(TcpStream),
    Web(Box<Web>),
}

pub(crate) async fn open(stream: TcpStream, url: &str, header: &[u8]) -> io::Result<Socket> {
    let mut request = url.into_client_request().map_err(io::Error::other)?;
    request
        .headers_mut()
        .insert("Sec-WebSocket-Protocol", "binary".parse().unwrap());
    let config = WebSocketConfig::default()
        .read_buffer_size(8192)
        .write_buffer_size(0)
        .max_write_buffer_size(MAX_FRAME + 1024)
        .max_message_size(Some(MAX_FRAME))
        .max_frame_size(Some(MAX_FRAME));
    let (mut socket, _) = client_async_tls_with_config(request, stream, Some(config), None)
        .await
        .map_err(io::Error::other)?;
    socket
        .send(Message::binary(header.to_vec()))
        .await
        .map_err(io::Error::other)?;
    Ok(Socket::Web(Box::new(socket)))
}

struct WebWriter(SplitSink<Web, Message>);
impl BatchWriter for WebWriter {
    async fn send_batch(&mut self, data: &mut Vec<u8>) -> io::Result<()> {
        self.0
            .send(Message::binary(std::mem::take(data)))
            .await
            .map_err(io::Error::other)
    }
}

impl Socket {
    pub(crate) async fn run(self, wire: Wire, pipes: &Pipes, serial: &mut u64) -> io::Result<()> {
        match self {
            Self::Tcp(socket) => {
                if wire.encrypt.is_none() && wire.decrypt.is_none() && wire.padding.is_none() {
                    crate::pump_direct(socket, pipes, serial).await
                } else {
                    let (rd, wr) = socket.into_split();
                    pump(rd, wr, wire, pipes, serial).await
                }
            }
            Self::Web(socket) => {
                let (wr, rd) = (*socket).split();
                let bytes = rd.filter_map(|message| {
                    ready(match message {
                        Ok(Message::Binary(bytes)) => Some(Ok(bytes)),
                        Ok(Message::Ping(_) | Message::Pong(_)) => None,
                        Ok(Message::Close(_)) => Some(Err(io::ErrorKind::UnexpectedEof.into())),
                        Ok(_) => Some(Err(io::ErrorKind::InvalidData.into())),
                        Err(err) => Some(Err(io::Error::other(err))),
                    })
                });
                pump(StreamReader::new(bytes), WebWriter(wr), wire, pipes, serial).await
            }
        }
    }
}
